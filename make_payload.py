"""Crea payload.zip: il programma compilato (app/) + il codice sorgente (src/) per l'installatore."""
import zipfile
from pathlib import Path

root = Path(__file__).parent
dist = root / "dist" / "GitQuick"
SRC = ["gitquick.py", "installer.py", "make_icon.py", "make_payload.py", "build.bat", "build_installer.bat",
       "Apri cartella log.bat", "version_app.txt", "version_setup.txt", "README.md"]

assert (dist / "GitQuick.exe").exists(), "Compila prima il programma (dist\\GitQuick)."
out = root / "payload.zip"
n = 0
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
    for f in sorted(dist.rglob("*")):
        if f.is_file():
            z.write(f, "app/" + f.relative_to(dist).as_posix())
            n += 1
    for name in SRC:
        if (root / name).exists():
            z.write(root / name, "src/" + name)
            n += 1
    for f in sorted((root / "assets").glob("*")):
        z.write(f, "src/assets/" + f.name)
        n += 1
print(f"payload.zip: {n} file, {out.stat().st_size / 1024 / 1024:.1f} MB")
