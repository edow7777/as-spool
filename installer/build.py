"""Build an offline per-user Windows setup from the exact full release ZIP."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "checks")]
import release
from ehlib.brand import DISPLAY_NAME, FILE_STEM
from ehlib.release_rules import VERSION
from ehlib.store import directory, plain


def build(archive):
    archive = archive.absolute()
    folder = directory(archive.parent)
    plain(archive, file_only=True)
    if folder.is_relative_to(ROOT) or archive.name != f"{FILE_STEM}-{VERSION}.zip":
        raise ValueError("ソースの外にある全体版のZIPを指定してください。")
    if (DISPLAY_NAME, FILE_STEM) != ("A’s Spool", "AsSpool"):
        raise ValueError("セットアップの名称を確認してください。")
    match = re.fullmatch(r"(\d+\.\d+\.\d+)(?:-rc\.(\d+))?", VERSION)
    if not match:
        raise ValueError("版番号を確認してください。")
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework/v4.0.30319/csc.exe"
    contents = release.bundle(release.verify())
    target = folder / f"{FILE_STEM}-Setup.exe"
    if target.exists():
        raise FileExistsError("出力先に同名のセットアップがあります。")
    with TemporaryDirectory(dir=folder) as temp:
        path = Path(temp)
        digest = release.write_archive(path / "payload.zip", contents)
        if archive.read_bytes() != (path / "payload.zip").read_bytes():
            raise ValueError("ZIP全体が検査済みソースからの生成結果と一致しません。")
        number = match[1] + "." + (match[2] or "0")
        source = contents[f"{FILE_STEM}/installer/Setup.cs"].decode("utf-8")
        for key, value in {"NAME": DISPLAY_NAME, "STEM": FILE_STEM, "VERSION": VERSION,
                           "NUMBER": number, "HASH": digest}.items():
            source = source.replace("@" + key + "@", value)
        (path / "Setup.cs").write_text(source, encoding="utf-8")
        subprocess.run([str(compiler), "/nologo", "/target:winexe", "/optimize+", "/debug-",
                        "/codepage:65001", "/r:System.IO.Compression.dll", "/resource:payload.zip,payload",
                        "/out:" + target.name, "Setup.cs"], cwd=path, check=True)
        # Windows rename refuses an existing destination, including a competing build.
        (path / target.name).rename(target)
    return f"{sha256(target.read_bytes()).hexdigest()}  {target.name}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    try:
        print(build(parser.parse_args().archive))
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
