#!/usr/bin/env python3
"""回归检查研究结果的可追溯元数据、页面就绪参数和拆解分析范围。"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_web_evidence_metadata() -> None:
    from studio.research import web_evidence as we

    with tempfile.TemporaryDirectory(prefix="mediar-research-quality-") as td:
        out = Path(td) / "evidence.png"
        seen = {}

        def fake_run(cmd, **kwargs):
            seen["cmd"] = list(cmd)
            seen["kwargs"] = kwargs
            out.write_bytes(b"fake-png")
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout=json.dumps({
                    "ok": True,
                    "out": str(out),
                    "title": "定价页",
                    "final_url": "https://example.com/pricing?locale=zh",
                    "canonical_url": "https://example.com/pricing",
                    "content_excerpt": "月费 99 元",
                    "content_sha256": "ignored-by-python-wrapper",
                    "warnings": [],
                }) + "\n",
                stderr="",
            )

        old_run = we.ffmpeg_compat.run
        old_resolve = we.ffmpeg_compat.resolve
        we.ffmpeg_compat.run = fake_run
        we.ffmpeg_compat.resolve = lambda name: "/fake/node"
        try:
            got = we.capture_web_evidence(
                "https://example.com/pricing",
                out,
                selector="#pricing",
                highlight_text="99 元",
                ready_selector="#pricing-loaded",
                timeout_ms=12_000,
            )
        finally:
            we.ffmpeg_compat.run = old_run
            we.ffmpeg_compat.resolve = old_resolve

        assert got["schema"] == "mediar.research-evidence/1", got
        assert got["source_type"] == "webpage" and got["evidence_type"] == "screenshot", got
        assert got["out_path"] == str(out.resolve()), got
        assert got["canonical_url"] == "https://example.com/pricing", got
        assert got["source"]["canonical_url"] == "https://example.com/pricing", got
        assert got["screenshot_sha256"] == hashlib.sha256(b"fake-png").hexdigest(), got
        assert got["content_sha256"] == hashlib.sha256("月费 99 元".encode("utf-8")).hexdigest(), got
        assert got["evidence_id"].startswith("web:") and got["confidence"] == "medium", got
        assert "--ready-selector" in seen["cmd"] and "#pricing-loaded" in seen["cmd"], seen
        assert "--timeout-ms" in seen["cmd"] and "12000" in seen["cmd"], seen
        assert seen["kwargs"]["timeout"] == 17.0, seen


def test_web_evidence_timeout_is_actionable() -> None:
    from studio.research import web_evidence as we

    with tempfile.TemporaryDirectory(prefix="mediar-research-timeout-") as td:
        old_run = we.ffmpeg_compat.run
        old_resolve = we.ffmpeg_compat.resolve
        we.ffmpeg_compat.run = lambda *args, **kwargs: (_ for _ in ()).throw(
            subprocess.TimeoutExpired(args[0], kwargs.get("timeout"))
        )
        we.ffmpeg_compat.resolve = lambda name: "/fake/node"
        try:
            try:
                we.capture_web_evidence("https://example.com", Path(td) / "x.png", timeout_ms=8_000)
            except RuntimeError as exc:
                assert "超时" in str(exc) and "example.com" in str(exc), exc
            else:
                raise AssertionError("截图超时应转成可读 RuntimeError")
        finally:
            we.ffmpeg_compat.run = old_run
            we.ffmpeg_compat.resolve = old_resolve


def test_web_evidence_rejects_error_pages() -> None:
    """网页返回 4xx/5xx（比如被限流的 429）时截到的是错误页：必须报错、不留图，不能当证据。"""
    from studio.research import web_evidence as we

    with tempfile.TemporaryDirectory(prefix="mediar-research-errpage-") as td:
        out = Path(td) / "evidence.png"

        def fake_run(cmd, **kwargs):
            out.write_bytes(b"error-page-png")
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({
                "ok": True, "out": str(out), "title": "Wikimedia Error", "http_status": 429,
                "final_url": "https://example.com/x", "content_excerpt": "Too Many Requests", "warnings": [],
            }) + "\n", stderr="")

        old_run, old_resolve = we.ffmpeg_compat.run, we.ffmpeg_compat.resolve
        we.ffmpeg_compat.run = fake_run
        we.ffmpeg_compat.resolve = lambda name: "/fake/node"
        try:
            try:
                we.capture_web_evidence("https://example.com/x", out)
            except RuntimeError as exc:
                assert "429" in str(exc) and "错误页" in str(exc), exc
            else:
                raise AssertionError("HTTP 429 的错误页不应当作证据返回")
            assert not out.exists(), "错误页截图应删掉"
        finally:
            we.ffmpeg_compat.run, we.ffmpeg_compat.resolve = old_run, old_resolve


def test_web_evidence_real_chrome_http_error() -> None:
    """本机起一个只回 429 的小服务，用真 Chrome 抓：要失败；200 的页面照常抓到并带 http_status。"""
    import http.server
    import threading
    from studio import ffmpeg_compat
    from studio.research import web_evidence as we

    if not (ffmpeg_compat.resolve("node") and (shutil.which("chromium") or shutil.which("google-chrome") or Path("/opt/pw-browsers/chromium").exists())):
        print("[SKIP] 没有 node / Chrome")
        return

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            code = 429 if self.path.startswith("/limited") else 200
            body = "<html><head><title>{}</title></head><body><h1>{}</h1></body></html>".format(
                "Too Many Requests" if code == 429 else "正常页", "请稍后再试" if code == 429 else "月费 99 元").encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = "http://127.0.0.1:%d" % srv.server_address[1]
    env_bin = os.environ.get("MEDIAR_CHROME_BIN")
    try:
        with tempfile.TemporaryDirectory(prefix="mediar-research-realerr-") as td:
            if not env_bin and Path("/opt/pw-browsers/chromium").exists():
                # 容器里以 root 跑，Chrome 要 --no-sandbox：用一个包装脚本
                wrap = Path(td) / "chrome_nosandbox.sh"
                wrap.write_text('#!/bin/sh\nexec /opt/pw-browsers/chromium --no-sandbox "$@"\n', encoding="utf-8")
                wrap.chmod(0o755)
                os.environ["MEDIAR_CHROME_BIN"] = str(wrap)
            try:
                we.capture_web_evidence(base + "/limited", Path(td) / "bad.png", timeout_ms=30_000, wait_ms=800)
            except RuntimeError as exc:
                assert "429" in str(exc), exc
            else:
                raise AssertionError("真 Chrome 抓 429 页应失败")
            ok = we.capture_web_evidence(base + "/ok", Path(td) / "ok.png", timeout_ms=30_000, wait_ms=800)
            assert ok["http_status"] == 200 and (Path(td) / "ok.png").stat().st_size > 0, ok
    finally:
        srv.shutdown()
        if not env_bin:
            os.environ.pop("MEDIAR_CHROME_BIN", None)


def test_materialized_evidence_keeps_provenance() -> None:
    from studio import director
    from studio.research import web_evidence as we

    with tempfile.TemporaryDirectory(prefix="mediar-research-materialize-") as td:
        root = Path(td)
        seen = {}

        def fake_capture(url, out_png, **kwargs):
            seen["url"] = url
            seen["kwargs"] = kwargs
            Path(out_png).write_bytes(b"evidence")
            return {
                "ok": True,
                "schema": "mediar.research-evidence/1",
                "source_type": "webpage",
                "evidence_type": "screenshot",
                "domain": "example.com",
                "title": "官方定价",
                "final_url": url + "?loaded=1",
                "canonical_url": url,
                "retrieved_at": "2026-12-12T00:00:00+00:00",
                "content_excerpt": "月费 99 元",
                "content_sha256": "content-hash",
                "screenshot_sha256": "image-hash",
                "warnings": ["测试警告"],
                "evidence_id": "web:image-hash",
                "confidence": "low",
                "confidence_basis": "capture_completeness",
            }

        old_capture = we.capture_web_evidence
        we.capture_web_evidence = fake_capture
        try:
            spec = {
                "evidence_urls": [{
                    "url": "https://example.com/pricing",
                    "selector": "#pricing",
                    "highlight_text": "99 元",
                    "ready_selector": "#loaded",
                    "timeout_ms": 9000,
                }],
                "scenes": [{
                    "template_id": "FE_12_evidence_over_presenter",
                    "props": {"events": [{"type": "web_evidence_window", "img": ""}]},
                }],
            }
            materialized, meta = director._materialize_web_evidence(spec, root)
        finally:
            we.capture_web_evidence = old_capture

        assert seen["kwargs"] == {
            "selector": "#pricing",
            "highlight_text": "99 元",
            "ready_selector": "#loaded",
            "timeout_ms": 9000,
        }, seen
        assert meta[0]["schema"] == "mediar.research-evidence/1", meta
        assert meta[0]["canonical_url"] == "https://example.com/pricing", meta
        assert meta[0]["screenshot_sha256"] == "image-hash", meta
        assert meta[0]["evidence_id"] == "web:image-hash" and meta[0]["confidence"] == "low", meta
        assert meta[0]["warnings"] == ["测试警告"], meta
        assert meta[0]["used"] is True, meta
        event = materialized["scenes"][0]["props"]["events"][0]
        assert event["evidence_id"] == "web:image-hash" and event["canonical_url"] == "https://example.com/pricing", event


def test_dissection_records_scope_and_source_identity() -> None:
    # The full research extension owns numpy/Pillow. This metadata test replaces
    # those optional imports because it stubs every numeric/image operation.
    fake_numpy = types.ModuleType("numpy")
    fake_numpy.linspace = lambda start, stop, count: [start + (stop - start) * i / max(1, count - 1) for i in range(count)]
    fake_pil = types.ModuleType("PIL")
    fake_pil_image = types.ModuleType("PIL.Image")
    fake_pil_draw = types.ModuleType("PIL.ImageDraw")
    fake_pil_font = types.ModuleType("PIL.ImageFont")
    fake_pil.Image = fake_pil_image
    fake_pil.ImageDraw = fake_pil_draw
    fake_pil.ImageFont = fake_pil_font
    old_modules = {name: sys.modules.get(name) for name in ("numpy", "PIL", "PIL.Image", "PIL.ImageDraw", "PIL.ImageFont")}
    sys.modules.update({
        "numpy": fake_numpy,
        "PIL": fake_pil,
        "PIL.Image": fake_pil_image,
        "PIL.ImageDraw": fake_pil_draw,
        "PIL.ImageFont": fake_pil_font,
    })
    from studio.research import dissect

    with tempfile.TemporaryDirectory(prefix="mediar-research-dissect-") as td:
        root = Path(td)
        video = root / "reference.mp4"
        video.write_bytes(b"reference-video")

        old_probe = dissect.probe_video
        old_cuts = dissect.analyze_cuts
        old_visuals = dissect.analyze_visuals
        old_sheet = dissect._extract_sheet
        dissect.probe_video = lambda path: {
            "width": 1920,
            "height": 1080,
            "aspect_ratio": 1.778,
            "orientation": "horizontal_16x9",
            "fps": 30.0,
            "duration_s": 12.0,
            "has_audio": False,
            "bitrate_kbps": 1000.0,
            "size_mb": 0.01,
        }
        dissect.analyze_cuts = lambda path, analyze_s: {"cut_count": 1, "asl_median_s": 6.0}
        dissect.analyze_visuals = lambda path, meta, analyze_s: ({"content_static_pct": 10.0}, [2.0])

        def fake_sheet(path, out_jpg, timestamps, cols, thumb_w, title_prefix=""):
            Path(out_jpg).write_bytes(b"sheet")
            return Path(out_jpg)

        dissect._extract_sheet = fake_sheet
        try:
            result = dissect.dissect_video(video, root / "out", max_analyze_s=6.0)
        finally:
            dissect.probe_video = old_probe
            dissect.analyze_cuts = old_cuts
            dissect.analyze_visuals = old_visuals
            dissect._extract_sheet = old_sheet
            for name, value in old_modules.items():
                if value is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = value

        analysis = result["analysis"]
        assert analysis["analyzer"] == "mediar.research.dissect", analysis
        assert analysis["source_sha256"] == hashlib.sha256(b"reference-video").hexdigest(), analysis
        assert analysis["coverage_ratio"] == 0.5, analysis
        assert analysis["confidence"] == "low", analysis
        assert any("只分析了前" in warning for warning in analysis["warnings"]), analysis
        assert any("没有音轨" in warning for warning in analysis["warnings"]), analysis
        assert (root / "out" / "forensics.json").is_file()


def main() -> None:
    tests = [
        test_web_evidence_metadata,
        test_web_evidence_timeout_is_actionable,
        test_web_evidence_rejects_error_pages,
        test_web_evidence_real_chrome_http_error,
        test_materialized_evidence_keeps_provenance,
        test_dissection_records_scope_and_source_identity,
    ]
    for test in tests:
        test()
        print(f"[PASS] {test.__name__}")
    print(f"{len(tests)}/{len(tests)} 通过")


if __name__ == "__main__":
    main()
