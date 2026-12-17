"""Enrichment renderer (Scrapling): a failed `scrapling install` must not disable a working `extract fetch`."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app.agent.source_enrichment as se  # noqa: E402


class _Proc:
    def __init__(self, returncode=0, stdout=""):
        self.returncode, self.stdout, self.stderr = returncode, stdout, ""


def test_render_survives_a_failed_scrapling_install(monkeypatch):
    """RENDER_INSTALL_BEST_EFFORT (cas réel 2026-12-17 : `scrapling install` échoue sur `patchright install-deps`,
    qui exige root, alors que `extract fetch` fonctionne) : un install non-zéro ne désactive jamais le rendu, et
    l'install n'est tenté qu'une seule fois (plus de relance de l'install lente à chaque appel)."""
    se._RENDERER_PREPARED = False
    calls = {"install": 0, "fetch": 0}

    def fake_run(argv, capture_output=True, text=True, timeout=None):
        if argv[1] == "install":
            calls["install"] += 1
            return _Proc(returncode=1, stdout="E: Permission denied (install-deps chromium)")
        if argv[1:3] == ["extract", "fetch"]:
            calls["fetch"] += 1
            Path(argv[4]).write_text("# Poste\n\n**Missions**\n- du C", encoding="utf-8")   # Markdown, comme Scrapling
            return _Proc(returncode=0)
        return _Proc(returncode=0)

    monkeypatch.setattr(se.shutil, "which", lambda cmd: "/usr/bin/scrapling")
    monkeypatch.setattr(se.subprocess, "run", fake_run)
    ctx = SimpleNamespace(config={"render": {"enabled": True, "cmd": "scrapling", "timeout_ms": 30000,
                                             "timeout_s": 90, "install_timeout_s": 300}})

    first = se._render_page(ctx, "https://x.example/job")
    second = se._render_page(ctx, "https://x.example/job2")
    assert first and "Missions" in first and "du C" in first          # install non-zéro n'a pas désactivé le rendu
    assert second and "Missions" in second
    assert calls == {"install": 1, "fetch": 2}                        # install une fois, puis réutilisé


def test_render_returns_none_when_disabled(monkeypatch):
    """Rendu désactivé (`render.enabled` faux) : aucun sous-processus n'est lancé, repli silencieux sur None."""
    se._RENDERER_PREPARED = False

    def boom(*a, **k):                                                # ne doit jamais être appelé
        raise AssertionError("no subprocess when render is disabled")

    monkeypatch.setattr(se.subprocess, "run", boom)
    ctx = SimpleNamespace(config={"render": {"enabled": False, "cmd": "scrapling"}})
    assert se._render_page(ctx, "https://x.example/job") is None
