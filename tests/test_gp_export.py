from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile

from music2bass.config import Settings
from music2bass.gp_export import export_and_validate_gp, inspect_gpif_container
from music2bass.scoring import build_score, expand_score_to_alphatab_beats


def _score(bpm=100, time_signature="4/4", title='He said "Bass" \\ 声部'):
    notes = [
        {"start_sec": 0.2, "end_sec": 1.65, "midi": 28, "velocity": 96, "confidence": 0.9, "source": "test"},
        {"start_sec": 1.8, "end_sec": 3.55, "midi": 33, "velocity": 94, "confidence": 0.9, "source": "test"},
        {"start_sec": 3.8, "end_sec": 4.15, "midi": 40, "velocity": 88, "confidence": 0.8, "source": "test"},
        {"start_sec": 4.5, "end_sec": 5.75, "midi": 43, "velocity": 86, "confidence": 0.8, "source": "test"},
    ]
    return build_score(
        notes, duration_sec=6.2, bpm=bpm, time_signature=time_signature, mode="bass_remix",
        title=title, subtitle="demo.wav", track_name="四弦贝斯 · 测试轨", max_fret=24,
    )


def test_alphaTab_export_roundtrip_validates_gpif_and_every_pitch(tmp_path):
    settings = Settings.from_env()
    score = _score()
    score_path = tmp_path / "score.json"
    score_path.write_text(json.dumps(score, ensure_ascii=False, indent=2), encoding="utf-8")
    gp_path = tmp_path / "bass.gp"
    report_path = tmp_path / "gp_validation.json"
    combined = export_and_validate_gp(
        settings, score_path=score_path, output_gp=gp_path, report_path=report_path
    )
    node_report = combined["node"]
    container = combined["container"]
    assert combined["validated"] is True
    assert report_path.is_file()
    persisted = json.loads(report_path.read_text(encoding="utf-8"))
    assert persisted["validated"] is True
    assert gp_path.read_bytes()[:4] == b"PK\x03\x04"

    # alphaTab 1.9.0 reload assertions (performed inside scripts/gp_export.mjs).
    assert node_report["alphatab_version"] == "1.9.0"
    assert node_report["track_count"] == 1
    assert node_report["staff_count"] == 1
    assert node_report["string_count"] == 4
    assert node_report["tuning_high_to_low"] == [43, 38, 33, 28]  # alphaTab string order G2..E1
    assert node_report["tuning_low_to_high"] == [28, 33, 38, 43]
    assert node_report["show_tablature"] is True
    assert node_report["show_standard_notation"] is True
    assert node_report["tempo"] == 100
    assert node_report["time_signature"] == [4, 4]
    assert node_report["bar_count"] == score["bar_count"]
    expected_beats = expand_score_to_alphatab_beats(score)
    expected_note_beats = [b for b in expected_beats if not b["is_rest"]]
    expected_attacks = [b for b in expected_note_beats if not b["tie_destination"]]
    assert node_report["logical_note_count"] == 4
    assert node_report["note_attack_count"] == len(expected_attacks)
    assert node_report["notated_beat_count"] == len(expected_beats)
    assert node_report["pitch_string_fret_checks"] == len(expected_note_beats)
    assert node_report["checks_count"] >= 50
    assert node_report["track_name"] == "四弦贝斯 · 测试轨"
    assert "He said" in node_report["title"] and "Bass" in node_report["title"]
    # Tuning order inside alphaTex is high-to-low, while GPIF stores low-to-high pitches.
    assert "\\tuning G2 D2 A1 E1" in node_report["alpha_tex"]
    assert "\\staff{score tabs}" in node_report["alpha_tex"]
    assert "\\clef bass" in node_report["alpha_tex"]
    # Cross-bar tie and a within-bar tied duration are present in score.json/expansion.
    assert any(n["tie_from_prev"] for n in score["notes"])
    assert any(n["tie_to_next"] for n in score["notes"])

    # Independent Python ZIP/GPIF check, separate from alphaTab's read-back.
    assert container["valid"] is True and container["zip_readable"] is True
    assert container["gp_version"].startswith("8.")
    assert container["encoding"] == "GP8"
    assert container["gpif_track_count"] == 1
    assert container["gpif_tuning_low_to_high"] == [28, 33, 38, 43]
    assert container["gpif_instrument"] == "Bass"
    assert container["gpif_tuning_label"] == "Bass Standard Tuning"
    assert "Content/score.gpif" in container["entries"]
    with zipfile.ZipFile(gp_path) as archive:
        assert archive.testzip() is None
        root = ET.fromstring(archive.read("Content/score.gpif"))
        assert root.tag == "GPIF"
        assert root.findtext("GPVersion").startswith("8.")
        assert len(root.findall("./Tracks/Track")) == 1
        assert root.findtext(".//Property[@name='Tuning']/Pitches") == "28 33 38 43"
        assert root.findtext(".//Property[@name='Tuning']/Instrument") == "Bass"
    assert inspect_gpif_container(gp_path)["valid"] is True


def test_export_roundtrip_for_three_four_and_six_eight(tmp_path):
    settings = Settings.from_env()
    for time_signature in ("3/4", "6/8"):
        score = _score(bpm=88, time_signature=time_signature)
        score_path = tmp_path / f"score-{time_signature.replace('/', '-')}.json"
        gp_path = tmp_path / f"bass-{time_signature.replace('/', '-')}.gp"
        score_path.write_text(json.dumps(score, ensure_ascii=False), encoding="utf-8")
        report = export_and_validate_gp(
            settings, score_path=score_path, output_gp=gp_path,
            report_path=tmp_path / f"report-{time_signature.replace('/', '-')}.json",
        )
        node = report["node"]
        assert node["validated"] is True
        assert node["time_signature"] == [int(time_signature[0]), int(time_signature[2])]
        assert node["tempo"] == 88
        assert node["note_attack_count"] == len(
            [b for b in expand_score_to_alphatab_beats(score) if not b["is_rest"] and not b["tie_destination"]]
        )
        assert gp_path.stat().st_size > 500

