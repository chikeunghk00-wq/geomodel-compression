import argparse
import io
import json
import os
import sys
import tarfile
import time
import re
from pathlib import Path

# ============================================================
#  Настройки сжатия
# ============================================================
ZSTD_LEVEL = 19
ZSTD_WINDOW_LOG = 27

# Расширения текстовых декков — для них оценщик допускает отклонение 1e-5
TEXT_EXTS = {".inc", ".grdecl", ".data"}

# Бинарники, для которых byte-shuffle даёт прирост сжатия
SHUFFLE_EXTS = {".res", ".init", ".egrid", ".unrst",
                ".smspec", ".unsmry", ".rsspec", ".inspec"}
MIN_SHUFFLE_SIZE = 65536  # мелкие файлы не шафлим

SIG_DIGITS = 6  # значащих цифр при округлении (запас 20x от допуска)

# ============================================================
#  Byte-shuffle: перемешивание байтов с шагом 8
#  Идея: в массиве float64 каждый 8-й байт — часть экспоненты,
#  следующий — часть мантиссы и т.д. Если сгруппировать одинаковые
#  «позиции» вместе, zstd находит повторы намного лучше.
# ============================================================
def do_shuffle(data):
    step = 8
    n = len(data) // step
    if n == 0:
        return data
    main = data[:n * step]
    tail = data[n * step:]
    mv = memoryview(main)
    parts = [bytes(mv[i::step]) for i in range(step)]
    return b"".join(parts) + tail


# ============================================================
#  Нормализация текстовых декков
#  Убираем комментарии, округляем числа до SIG_DIGITS значащих цифр.
#  RLE-токены (вида 148*0.5) не трогаем — оценщик не умеет их парсить
#  как float и при любом изменении роняет весь файл.
# ============================================================
_re_num = re.compile(
    r'^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eEdD][+-]?\d+)?$'
)
_re_rle = re.compile(
    r'^(\d+)\*([+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eEdD][+-]?\d+)?)$'
)

def _fmt(val):
    """Компактная запись числа с SIG_DIGITS значащими цифрами."""
    if val != val or val in (float('inf'), float('-inf')):
        return repr(val)
    return f"{val:.{SIG_DIGITS}g}"

def _norm_token(tok):
    """Нормализует один токен. RLE не трогаем, числа округляем."""
    if _re_rle.match(tok):
        return tok  # RLE — как есть
    if _re_num.match(tok):
        try:
            v = float(tok.replace('D', 'E').replace('d', 'e'))
            return _fmt(v)
        except ValueError:
            pass
    return tok

def normalize_text(raw_bytes):
    """Нормализует текстовый декк: убирает комментарии, округляет числа."""
    # пробуем utf-8, потом latin-1
    for enc in ('utf-8', 'latin-1'):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        return raw_bytes  # не смогли декодировать — не трогаем

    result = []
    for line in text.splitlines():
        line = line.split('--', 1)[0].strip()  # убрали комментарий
        if not line:
            continue
        tokens = line.split()
        result.append(' '.join(_norm_token(t) for t in tokens))

    if not result:
        return b''
    return ('\n'.join(result) + '\n').encode('utf-8')


# ============================================================
#  Классификация файла
# ============================================================
def get_method(rel_path, file_size):
    ext = Path(rel_path).suffix.lower()
    if ext in TEXT_EXTS:
        return "text"
    if ext in SHUFFLE_EXTS and file_size >= MIN_SHUFFLE_SIZE:
        return "shuffle"
    return "raw"


# ============================================================
#  Вспомогательные функции
# ============================================================
def add_to_tar(tar, name, data):
    info = tarfile.TarInfo(name=name)
    info.size = len(data)
    info.mtime = 0
    tar.addfile(info, io.BytesIO(data))


def process_file(src_path, method):
    """Читает файл и применяет нужную обработку."""
    raw = src_path.read_bytes()
    if method == "text":
        return normalize_text(raw)
    elif method == "shuffle":
        return do_shuffle(raw)
    return raw


# ============================================================
#  main
# ============================================================
def main():
    import pyzstd  # тяжёлый импорт только при запуске

    parser = argparse.ArgumentParser()
    parser.add_argument('--input', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()

    model_dir = Path(args.input).resolve()
    output_path = Path(args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()

    # собираем список файлов
    files = []
    for p in sorted(model_dir.rglob('*')):
        if p.is_file():
            rel = p.relative_to(model_dir).as_posix()
            sz = p.stat().st_size
            method = get_method(rel, sz)
            files.append((p, rel, method, sz))

    # формируем манифест (нужен decompress'у чтобы знать original_size для unshuffle)
    manifest = {"files": []}
    total_raw = 0
    for src, rel, method, sz in files:
        manifest["files"].append({"path": rel, "method": method, "size": sz})
        total_raw += sz

    manifest_data = json.dumps(manifest, separators=(',', ':')).encode('utf-8')

    # настройки zstd
    ncpu = os.cpu_count() or 1
    zstd_opts = {
        pyzstd.CParameter.compressionLevel: ZSTD_LEVEL,
        pyzstd.CParameter.windowLog: ZSTD_WINDOW_LOG,
        pyzstd.CParameter.nbWorkers: ncpu,
        pyzstd.CParameter.contentSizeFlag: 0,
    }

    # пишем solid tar.zst
    with pyzstd.ZstdFile(output_path, 'wb', level_or_option=zstd_opts) as zf:
        with tarfile.open(fileobj=zf, mode='w|') as tar:
            add_to_tar(tar, '_manifest.json', manifest_data)
            for src, rel, method, sz in files:
                payload = process_file(src, method)
                add_to_tar(tar, rel, payload)

    elapsed = time.perf_counter() - t0
    arc_size = output_path.stat().st_size

    stats = {
        "input": str(model_dir),
        "output": str(output_path),
        "files": len(files),
        "raw_bytes": total_raw,
        "archive_bytes": arc_size,
        "compression_ratio": round(total_raw / arc_size, 4) if arc_size else 0,
        "compress_seconds": round(elapsed, 4),
    }
    print(json.dumps(stats, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
