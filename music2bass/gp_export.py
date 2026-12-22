from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from .audio import run_command
from .config import Settings, resolve_node
from .errors import AppError


def check_gp_dependencies(settings: Settings) -> list[str]:
    missing: list[str] = []
    try:
        resolve_node(settings)
    except Exception:
        missing.append("node")
    script = settings.scripts_dir / "gp_export.mjs"
    if not script.is_file():
        missing.append("scripts/gp_export.mjs")
    package = settings.node_modules_dir / "@coderline" / "alphatab" / "dist" / "alphaTab.js"
    if not package.is_file():
        missing.append("node_modules/@coderline/alphatab")
    return missing


def inspect_gpif_container(gp_path: Path) -> dict[str, Any]:
    if not gp_path.is_file() or gp_path.stat().st_size < 100:
        raise AppError("GP_VALIDATION_FAILED", "导出的 .gp 文件不存在或为空。")
    try:
        with zipfile.ZipFile(gp_path, "r") as archive:
            bad_member = archive.testzip()
            if bad_member is not None:
                raise AppError("GP_VALIDATION_FAILED", "导出的 .gp ZIP 容器包含损坏条目。")
            entries = archive.namelist()
            required = ["VERSION", "Content/score.gpif"]
            if any(name not in entries for name in required):
                raise AppError("GP_VALIDATION_FAILED", "导出的 .gp 缺少必要的 GPIF 容器条目。")
            version_raw = archive.read("VERSION")
            gpif_bytes = archive.read("Content/score.gpif")
    except AppError:
        raise
    except Exception as exc:
        raise AppError("GP_VALIDATION_FAILED", "导出的 .gp 不是有效的 ZIP/GPIF 容器。") from exc
    try:
        root = ET.fromstring(gpif_bytes)
    except ET.ParseError as exc:
        raise AppError("GP_VALIDATION_FAILED", "导出的 .gp 中 Content/score.gpif 不是有效 XML。") from exc
    if root.tag != "GPIF":
        raise AppError("GP_VALIDATION_FAILED", "导出的 .gp 根节点不是 GPIF。")
    gp_version = (root.findtext("GPVersion") or "").strip()
    if not gp_version.startswith("8."):
        raise AppError(
            "GP_VALIDATION_FAILED",
            f"导出的容器 GPVersion 为 {gp_version!r}，不是 Guitar Pro 8 使用的 GPIF 版本。",
        )
    tracks = root.findall("./Tracks/Track")
    if len(tracks) != 1:
        raise AppError(
            "GP_VALIDATION_FAILED",
            f"GPIF 中应有且仅有一条音轨，实际为 {len(tracks)} 条。",
        )
    encoding = (root.findtext("./Encoding/EncodingDescription") or "").strip()
    tuning_node = root.find(
        "./Tracks/Track/Staves/Staff/Properties/Property[@name='Tuning']"
    )
    tuning_pitches: list[int] = []
    tuning_label = ""
    instrument_name = ""
    if tuning_node is not None:
        try:
            tuning_pitches = [int(part) for part in (tuning_node.findtext("Pitches") or "").split()]
        except ValueError:
            tuning_pitches = []
        tuning_label = (tuning_node.findtext("Label") or "").strip()
        instrument_name = (tuning_node.findtext("Instrument") or "").strip()
    if tuning_pitches != [28, 33, 38, 43] or instrument_name.lower() != "bass":
        raise AppError(
            "GP_VALIDATION_FAILED",
            "GPIF 中的定弦/乐器不是标准四弦贝斯（E1 A1 D2 G2）。",
            details={"tuning_pitches": tuning_pitches, "instrument": instrument_name},
        )
    return {
        "valid": True,
        "zip_readable": True,
        "entries": entries,
        "version_entry": version_raw.decode("utf-8", errors="replace").strip(),
        "gpif_xml_valid": True,
        "gp_version": gp_version,
        "encoding": encoding,
        "gpif_track_count": len(tracks),
        "gpif_bytes": len(gpif_bytes),
        "gpif_tuning_low_to_high": tuning_pitches,
        "gpif_tuning_label": tuning_label,
        "gpif_instrument": instrument_name,
    }


def export_and_validate_gp(
    settings: Settings,
    *,
    score_path: Path,
    output_gp: Path,
    report_path: Path,
) -> dict[str, Any]:
    missing = check_gp_dependencies(settings)
    if missing:
        raise AppError(
            "GP_EXPORT_DEPENDENCY_MISSING",
            "谱面导出依赖未就绪：" + "、".join(missing) + "。请先运行 scripts\\setup.ps1 并确认 Node.js 可用。",
            details={"missing": missing},
        )
    node = resolve_node(settings)
    script = settings.scripts_dir / "gp_export.mjs"
    output_gp.parent.mkdir(parents=True, exist_ok=True)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    node_report_path = report_path.with_name(report_path.stem + ".node.json")
    if node_report_path.exists():
        node_report_path.unlink()
    result = run_command(
        [
            node,
            str(script),
            "--score",
            str(score_path),
            "--out",
            str(output_gp),
            "--report",
            str(node_report_path),
        ],
        cwd=settings.root_dir,
        timeout=settings.gp_export_timeout_sec,
    )
    node_report: dict[str, Any] | None = None
    if node_report_path.is_file():
        try:
            node_report = json.loads(node_report_path.read_text(encoding="utf-8"))
        except Exception:
            node_report = None
    if result.returncode != 0 or not node_report or not node_report.get("validated"):
        reason = (node_report or {}).get("error") or (result.stderr or result.stdout or "").strip()[:500]
        raise AppError(
            "GP_VALIDATION_FAILED",
            "alphaTab 导出或回读校验失败，未交付未经校验的谱面。",
            details={"reason": reason, "exit_code": result.returncode},
        )
    container = inspect_gpif_container(output_gp)
    combined = {
        "validated": True,
        "node": node_report,
        "container": container,
        "checked_at": None,
    }
    tmp = report_path.with_name(report_path.name + ".tmp")
    tmp.write_text(json.dumps(combined, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, report_path)
    if node_report_path.exists():
        try:
            node_report_path.unlink()
        except OSError:
            pass
    return combined
