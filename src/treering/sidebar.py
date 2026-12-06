"""Install the bundled sidebar extension into Grok Build without Node or a marketplace."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import zipfile
from importlib import resources
from pathlib import Path
from xml.sax.saxutils import escape

EXTENSION_ID = "jiwoomap.treering"
CURSOR_CLI_PATHS = (
    "/Applications/Grok Build.app/Contents/Resources/app/bin/grok-build",
    "~/Applications/Grok Build.app/Contents/Resources/app/bin/grok-build",
    "/Applications/Grok Build.app/Contents/Resources/app/bin/cursor",
    "~/Applications/Grok Build.app/Contents/Resources/app/bin/cursor",
    "/Applications/Cursor.app/Contents/Resources/app/bin/cursor",
    "~/Applications/Cursor.app/Contents/Resources/app/bin/cursor",
)
# Where the Windows installers put each editor's command-line tool, relative to
# %LOCALAPPDATA%\Programs (user install, the default) or %ProgramFiles% (system install).
WINDOWS_VSCODE_CLI = ("Microsoft VS Code/bin/code.cmd",)
WINDOWS_CURSOR_CLI = ("cursor/resources/app/bin/cursor.cmd",)
CONTENT_TYPES = """<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension=".json" ContentType="application/json"/>
<Default Extension=".vsixmanifest" ContentType="text/xml"/>
<Default Extension=".js" ContentType="application/javascript"/>
<Default Extension=".svg" ContentType="image/svg+xml"/>
<Default Extension=".png" ContentType="image/png"/>
<Default Extension=".md" ContentType="text/markdown"/>
<Default Extension=".txt" ContentType="text/plain"/>
</Types>
"""
VSIX_MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011">
<Metadata>
<Identity Language="en-US" Id="{name}" Version="{version}" Publisher="{publisher}"/>
<DisplayName>{display}</DisplayName>
<Description xml:space="preserve">{description}</Description>
<Categories>Other</Categories>
<Properties><Property Id="Microsoft.VisualStudio.Code.Engine" Value="{engine}"/></Properties>
</Metadata>
<Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>
<Dependencies/>
<Assets>
<Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json"
  Addressable="true"/>
</Assets>
</PackageManifest>
"""


def source_dir() -> Path | None:
    packaged = Path(str(resources.files("treering").joinpath("sidebar")))
    checkout = Path(__file__).resolve().parents[2] / "integrations" / "vscode"
    return next((d for d in (packaged, checkout) if (d / "package.json").exists()), None)


def build_vsix(source: Path, dest: Path) -> Path:
    package = json.loads((source / "package.json").read_text(encoding="utf-8"))
    manifest = VSIX_MANIFEST.format(
        name=escape(package["name"]),
        version=escape(package["version"]),
        publisher=escape(package["publisher"]),
        display=escape(package.get("displayName", package["name"])),
        description=escape(package.get("description", "")),
        engine=escape(package["engines"]["vscode"]),
    )
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES)
        archive.writestr("extension.vsixmanifest", manifest)
        for file in sorted(source.rglob("*")):
            if not file.is_file() or file.suffix == ".vsix" or file.name.startswith("."):
                continue
            name = file.relative_to(source).as_posix()
            archive.write(file, f"extension/{'LICENSE.txt' if name == 'LICENSE' else name}")
    return dest


VSCODE_CLI_PATHS = (
    "/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code",
    "~/Applications/Visual Studio Code.app/Contents/Resources/app/bin/code",
)


def _windows_paths(relative: tuple[str, ...]) -> list[str]:
    roots = []
    if os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Programs")
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        if os.environ.get(variable):
            roots.append(Path(os.environ[variable]))
    return [str(root / rel) for root in roots for rel in relative]


def find_vscode_cli() -> str | None:
    found = shutil.which("code")
    if found:
        return found
    for candidate in (*VSCODE_CLI_PATHS, *_windows_paths(WINDOWS_VSCODE_CLI)):
        path = Path(candidate).expanduser()
        if path.exists():
            return str(path)
    return None


def _editors() -> dict[str, str | None]:
    return {"VS Code": find_vscode_cli(), "Grok Build": find_cursor_cli()}


def _run(cli: str, action: list[str]) -> str:
    done = subprocess.run([cli, *action], capture_output=True, text=True, timeout=120)
    if done.returncode == 0:
        return "ok"
    return (done.stderr.strip().splitlines() or ["failed"])[-1]


def install_everywhere() -> list[str]:
    source = source_dir()
    if source is None:
        return ["sidebar   skipped: the extension files are not part of this install"]
    lines = []
    with tempfile.TemporaryDirectory() as tmp:
        vsix = build_vsix(source, Path(tmp) / "treering-sidebar.vsix")
        for editor, cli in _editors().items():
            if not cli:
                continue
            outcome = _run(cli, ["--install-extension", str(vsix), "--force"])
            done = f"installed in {editor}: reload the window, then click the ring icon"
            lines.append(
                f"sidebar   {done if outcome == 'ok' else f'not installed in {editor}: {outcome}'}"
            )
    return lines


def remove_everywhere() -> list[str]:
    lines = []
    for editor, cli in _editors().items():
        if not cli:
            continue
        outcome = _run(cli, ["--uninstall-extension", EXTENSION_ID])
        lines.append(f"sidebar   {'removed from' if outcome == 'ok' else 'not found in'} {editor}")
    return lines


def find_cursor_cli() -> str | None:
    found = shutil.which("grok-build") or shutil.which("cursor")
    if found:
        return found
    for candidate in (*CURSOR_CLI_PATHS, *_windows_paths(WINDOWS_CURSOR_CLI)):
        path = Path(candidate).expanduser()
        if path.exists():
            return str(path)
    return None


def _cursor(action: list[str]) -> str | None:
    cli = find_cursor_cli()
    if not cli:
        return None
    done = subprocess.run([cli, *action], capture_output=True, text=True, timeout=120)
    if done.returncode == 0:
        return "ok"
    return (done.stderr.strip().splitlines() or ["failed"])[-1]


def install_sidebar() -> str:
    source = source_dir()
    if source is None:
        return "sidebar   skipped: the extension files are not part of this install"
    with tempfile.TemporaryDirectory() as tmp:
        vsix = build_vsix(source, Path(tmp) / "treering-sidebar.vsix")
        outcome = _cursor(["--install-extension", str(vsix), "--force"])
    if outcome is None:
        return "sidebar   skipped: Grok Build's command-line tool was not found on this machine"
    if outcome != "ok":
        return f"sidebar   not installed: {outcome}"
    return (
        "sidebar   installed in Grok Build: reload the window, then click the ring icon on the left"
    )


def remove_sidebar() -> str:
    outcome = _cursor(["--uninstall-extension", EXTENSION_ID])
    return (
        f"sidebar   {'removed from Grok Build' if outcome == 'ok' else 'not found in Grok Build'}"
    )
