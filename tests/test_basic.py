"""
Быстрые тесты: shuffle round-trip и нормализация текста.
Запуск: python -m pytest tests/ или python tests/test_basic.py
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from compress import do_shuffle, normalize_text, _norm_token, _fmt
from decompress import do_unshuffle


def test_shuffle_roundtrip():
    for size in [0, 7, 8, 15, 16, 100, 1024, 65537]:
        data = os.urandom(size)
        shuffled = do_shuffle(data)
        restored = do_unshuffle(shuffled, size)
        assert restored == data, f"shuffle fail at size={size}"
    print("shuffle roundtrip: OK")


def test_normalize_preserves_rle():
    assert _norm_token("148*0") == "148*0"
    assert _norm_token("11606*0.123456789") == "11606*0.123456789"
    assert _norm_token("3*0.5") == "3*0.5"
    print("RLE preservation: OK")


def test_normalize_rounds_numbers():
    assert _norm_token("0.123456789") == "0.123457"
    assert _norm_token("1234567.89") == "1.23457e+06"
    assert _norm_token("0") == "0"
    assert _norm_token("PORO") == "PORO"
    assert _norm_token("/") == "/"
    print("number rounding: OK")


def test_normalize_text_basic():
    inp = b"-- comment\nPORO\n  0.123456789 148*0 0.5\n/\n"
    out = normalize_text(inp)
    text = out.decode('utf-8')
    assert "comment" not in text  # комментарий удалён
    assert "148*0" in text        # RLE на месте
    assert "0.123457" in text     # число округлено
    print("normalize text: OK")


if __name__ == '__main__':
    test_shuffle_roundtrip()
    test_normalize_preserves_rle()
    test_normalize_rounds_numbers()
    test_normalize_text_basic()
    print("\nAll tests passed")
