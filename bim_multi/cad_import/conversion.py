from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from pathlib import Path


_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_VENDORED_WINDOWS_DWGREAD = (
    _PROJECT_ROOT / "vendor" / "libredwg" / "win64" / "dwgread.exe"
)


class CadConversionError(RuntimeError):
    """Raised when a DWG cannot be converted into the DXF interchange format."""


def _run(command: list[str], *, cwd: Path | None = None) -> None:
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CadConversionError(f"DWG converter failed to start: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "unknown error").strip()
        raise CadConversionError(
            f"DWG converter exited with code {completed.returncode}: {detail[:800]}"
        )


def _custom_command(source: Path, output: Path) -> str | None:
    template = os.getenv("BIM_MULTI_DWG_TO_DXF_COMMAND", "").strip()
    if not template:
        return None
    if "{input}" not in template or "{output}" not in template:
        raise CadConversionError(
            "BIM_MULTI_DWG_TO_DXF_COMMAND must contain {input} and {output}"
        )
    arguments = shlex.split(template, posix=os.name != "nt")
    command = [
        argument.replace("{input}", str(source)).replace("{output}", str(output))
        for argument in arguments
    ]
    _run(command, cwd=output.parent)
    return "configured_command"


def _libredwg(source: Path, output: Path) -> str | None:
    executable = shutil.which("dwgread")
    if executable is None:
        return None
    _run([executable, "-O", "DXF", "-o", str(output), str(source)])
    return "LibreDWG/dwgread"


def _is_wsl() -> bool:
    return bool(os.getenv("WSL_DISTRO_NAME")) or Path(
        "/proc/sys/fs/binfmt_misc/WSLInterop"
    ).exists()


def _wsl_windows_path(path: Path) -> str:
    try:
        completed = subprocess.run(
            ["wslpath", "-w", str(path.resolve())],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CadConversionError(f"Unable to translate WSL path: {exc}") from exc
    if completed.returncode != 0 or not completed.stdout.strip():
        detail = (completed.stderr or completed.stdout or "unknown error").strip()
        raise CadConversionError(f"Unable to translate WSL path: {detail[:400]}")
    return completed.stdout.strip()


def _vendored_libredwg(source: Path, output: Path) -> str | None:
    executable = _VENDORED_WINDOWS_DWGREAD
    if not executable.is_file():
        return None
    if os.name == "nt":
        source_argument = str(source.resolve())
        output_argument = str(output.resolve())
    elif _is_wsl():
        source_argument = _wsl_windows_path(source)
        output_argument = _wsl_windows_path(output)
    else:
        return None
    _run(
        [
            str(executable),
            "-O",
            "DXF",
            "-o",
            output_argument,
            source_argument,
        ],
        cwd=executable.parent,
    )
    return "LibreDWG/dwgread 0.14 (vendored win64)"


def _oda(source: Path, output: Path) -> str | None:
    try:
        from ezdxf.addons import odafc
    except ImportError:
        return None
    configured = os.getenv("ODA_FILE_CONVERTER", "").strip()
    if configured:
        if os.name == "nt":
            odafc.win_exec_path = configured
        else:
            odafc.unix_exec_path = configured
    if not odafc.is_installed():
        return None
    try:
        document = odafc.readfile(source, audit=True)
        document.saveas(output)
    except Exception as exc:
        raise CadConversionError(f"ODA File Converter failed: {exc}") from exc
    return "ODA File Converter"


def convert_to_dxf(source: Path, output_dir: Path) -> tuple[Path, str]:
    """Return a readable DXF path, using a configured DWG converter when needed."""
    suffix = source.suffix.lower()
    if suffix == ".dxf":
        return source, "native_dxf"
    if suffix != ".dwg":
        raise CadConversionError("CAD reference must be a .dwg or .dxf file")

    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f"{source.stem}.dxf"
    output.unlink(missing_ok=True)
    attempts: list[str] = []
    for converter in (_custom_command, _libredwg, _vendored_libredwg, _oda):
        try:
            backend = converter(source, output)
        except CadConversionError as exc:
            attempts.append(str(exc))
            continue
        if backend is None:
            continue
        if output.is_file() and output.stat().st_size > 0:
            return output, backend
        attempts.append(f"{backend} did not produce a DXF file")

    detail = f" Attempts: {' | '.join(attempts)}" if attempts else ""
    raise CadConversionError(
        "No usable DWG converter is configured. Install LibreDWG (dwgread), "
        "install ODA File Converter, or set BIM_MULTI_DWG_TO_DXF_COMMAND."
        + detail
    )
