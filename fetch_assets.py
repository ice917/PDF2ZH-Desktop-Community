"""Fetch optional-to-distribute runtime files after reviewing THIRD_PARTY.md."""
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
import shutil

ASSETS = Path(__file__).resolve().parent / 'assets'
FILES = {
    'LXGWNeoZhiSong.ttf': (
        'https://github.com/lxgw/LxgwNeoZhiSong/releases/download/v1.066/LXGWNeoZhiSong.ttf',
        '95936a086ff7ad8e8b30288dec0e20e817976fa1275d8f11a85b1e6144c8d017'),
    'layout.onnx': (
        'https://huggingface.co/wybxc/DocLayout-YOLO-DocStructBench-onnx/resolve/main/doclayout_yolo_docstructbench_imgsz1024.onnx',
        'fece9af02f618b603ff7921ccec6861d13e7e1f9830e091dfb7e8ad9311e5b21'),
}


def verify(path, digest):
    with path.open('rb') as stream:
        from hashlib import file_digest
        if file_digest(stream, sha256).hexdigest() != digest:
            raise ValueError(f'SHA-256 mismatch for {path.name}. Check the upstream release.')


def prepare(name, url, digest):
    dest = ASSETS / name
    if dest.exists():
        verify(dest, digest)
        return
    print('Downloading', url)
    with NamedTemporaryFile(dir=ASSETS, suffix='.part', delete=False) as stream:
        tmp = Path(stream.name)
    try:
        with urlopen(url, timeout=60) as response, tmp.open('wb') as stream:
            shutil.copyfileobj(response, stream)
        verify(tmp, digest)
        tmp.rename(dest)
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == '__main__':
    for name, args in FILES.items():
        prepare(name, *args)
        print(name, 'SHA-256 OK')
