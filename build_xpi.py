"""把 plugin/ 打包成 bilingual-pdf.xpi。改过 plugin/ 以后:先改 plugin/manifest.json 里的 version,再运行  python build_xpi.py"""
import json
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
with zipfile.ZipFile(HERE / "bilingual-pdf.xpi", "w", zipfile.ZIP_DEFLATED) as z:
    for name in ("manifest.json", "bootstrap.js", "icon.svg"):
        z.write(HERE / "plugin" / name, name)
print("bilingual-pdf.xpi", json.loads((HERE / "plugin/manifest.json").read_text(encoding="utf-8"))["version"])
