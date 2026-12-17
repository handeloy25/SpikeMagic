"""Download the free fonts the caption templates use into fonts/ (which is gitignored).

    python scripts/get_fonts.py

Downloads are checked against pinned SHA-256 hashes, and only the listed font and license files are
copied out of the archives. Montserrat ExtraBold (the default template) is not included: see README.
"""
import hashlib, io, os, sys, tarfile, urllib.request, zipfile

FONTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "fonts")

SOURCES = [
    dict(
        url="https://github.com/dejavu-fonts/dejavu-fonts/releases/download/version_2_37/dejavu-fonts-ttf-2.37.zip",
        sha256="7576310b219e04159d35ff61dd4a4ec4cdba4f35c00e002a136f00e96a908b0a",
        prefix="dejavu-fonts-ttf-2.37/",
        files={  # archive path -> name in fonts/
            "ttf/DejaVuSansCondensed-Bold.ttf": "DejaVuSansCondensed-Bold.ttf",
            "ttf/DejaVuSansCondensed-BoldOblique.ttf": "DejaVuSansCondensed-BoldOblique.ttf",
            "ttf/DejaVuSans.ttf": "DejaVuSans.ttf",
            "ttf/DejaVuSerif.ttf": "DejaVuSerif.ttf",
            "ttf/DejaVuSerif-Italic.ttf": "DejaVuSerif-Italic.ttf",
            "ttf/DejaVuSerif-Bold.ttf": "DejaVuSerif-Bold.ttf",
            "ttf/DejaVuSerif-BoldItalic.ttf": "DejaVuSerif-BoldItalic.ttf",
            "LICENSE": "LICENSE-DejaVu.txt",
        },
    ),
    dict(
        url="https://github.com/liberationfonts/liberation-fonts/files/7261482/liberation-fonts-ttf-2.1.5.tar.gz",
        sha256="7191c669bf38899f73a2094ed00f7b800553364f90e2637010a69c0e268f25d0",
        prefix="liberation-fonts-ttf-2.1.5/",
        files={
            "LiberationSans-Regular.ttf": "LiberationSans-Regular.ttf",
            "LiberationSans-Bold.ttf": "LiberationSans-Bold.ttf",
            "LiberationSans-Italic.ttf": "LiberationSans-Italic.ttf",
            "LiberationSans-BoldItalic.ttf": "LiberationSans-BoldItalic.ttf",
            "LICENSE": "LICENSE-Liberation.txt",
        },
    ),
]


def read_member(data, url, path):
    """Return one file's bytes from a .zip or .tar.gz without extracting anything else."""
    if url.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return z.read(path)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        member = t.getmember(path)
        if not member.isfile():
            raise ValueError(f"{path} is not a regular file")
        return t.extractfile(member).read()


def main():
    os.makedirs(FONTS, exist_ok=True)
    for src in SOURCES:
        print(f"downloading {src['url']}")
        data = urllib.request.urlopen(src["url"], timeout=120).read()
        digest = hashlib.sha256(data).hexdigest()
        if digest != src["sha256"]:
            sys.exit(f"checksum mismatch for {src['url']}: got {digest}, expected {src['sha256']}")
        for path, name in src["files"].items():
            with open(os.path.join(FONTS, name), "wb") as f:  # fixed names: archive paths never reach the disk
                f.write(read_member(data, src["url"], src["prefix"] + path))
            print(f"  fonts/{name}")


if __name__ == "__main__":
    main()
