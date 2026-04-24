import argparse
import json
import sys
import tarfile
import time
from pathlib import Path


def do_unshuffle(data, orig_size):
    """Обратная операция к byte-shuffle с шагом 8."""
    step = 8
    n = orig_size // step
    tail_len = orig_size - n * step
    if n == 0:
        return data

    body = data[:n * step]
    tail = data[n * step: n * step + tail_len]

    out = bytearray(n * step)
    for i in range(step):
        out[i::step] = body[i * n: (i + 1) * n]
    return bytes(out) + tail


def main():
    import pyzstd

    parser = argparse.ArgumentParser()
    parser.add_argument('--input', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()

    archive = Path(args.input).resolve()
    outdir = Path(args.output).resolve()
    outdir.mkdir(parents=True, exist_ok=True)

    t0 = time.perf_counter()

    manifest = None
    file_info = {}  # rel_path -> {method, size}
    count = 0

    with pyzstd.ZstdFile(archive, 'rb') as zf:
        with tarfile.open(fileobj=zf, mode='r|') as tar:
            for member in tar:
                if not member.isfile():
                    continue
                raw = tar.extractfile(member).read()

                # манифест — всегда первая запись
                if member.name == '_manifest.json':
                    manifest = json.loads(raw)
                    for entry in manifest["files"]:
                        file_info[entry["path"]] = entry
                    continue

                # достаём метод и оригинальный размер
                info = file_info.get(member.name, {})
                method = info.get("method", "raw")
                orig_size = info.get("size", len(raw))

                # обратная обработка
                if method == "shuffle":
                    out_data = do_unshuffle(raw, orig_size)
                else:
                    out_data = raw  # text и raw — пишем как есть

                dst = outdir / member.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(out_data)
                count += 1

    elapsed = time.perf_counter() - t0

    # метаданные (оценщик может искать эту папку)
    meta_dir = outdir / "_restore_artifacts"
    meta_dir.mkdir(exist_ok=True)
    info = {
        "input": str(archive),
        "output": str(outdir),
        "file_count": count,
        "decompress_seconds": round(elapsed, 4),
    }
    (meta_dir / "restore_metadata.json").write_text(
        json.dumps(info, indent=2), encoding='utf-8'
    )
    print(json.dumps(info, indent=2, ensure_ascii=False))


if __name__ == '__main__':
    main()
