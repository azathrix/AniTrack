"""Stage only public static files, sharing product artwork with the client."""
from pathlib import Path
from shutil import copyfile

source = Path(__file__).resolve().parent
output = source.parent / ".artifacts/site"
output.mkdir(exist_ok=True, parents=True)
copyfile(source.parent / "frontend/public/anitrack-icon.png", output / "anitrack-icon.png")
copyfile(source / "style.css", output / "style.css")
html = (source / "index.html").read_text("utf8").replace("../frontend/public/", "./")
(output / "index.html").write_text(html, encoding="utf8")
(output / ".nojekyll").touch()
