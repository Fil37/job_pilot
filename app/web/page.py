"""job_pilot — pages and web actions (Flask), on the Studio Kit shell.

Language and theme routes, translation, common variables and the CSP header with a nonce come from
studio-kit/demo/app.py. Long operations (runs) go to a background thread through agent000: a page never waits.
Every POST checks a CSRF token. Nothing here sends anything outside.
"""
from __future__ import annotations

import html
import io
import json
import re
import secrets
import threading
from pathlib import Path

from markupsafe import Markup

from flask import abort, g, redirect, render_template, request, send_file, session, url_for

from app.agent import NotFound, db_connect, runs_path
from app.agent.agent000_job_pilot import chain_label
from app.agent import supervision as sv
from app.agent.common_profile import load_profile
from app.agent.common_text import download_name
from app.agent import common_board, common_tp, common_tp_view
from app.agent.agent000_job_pilot import Orchestrator, application_params, build_digest

WEB_CHAINS = ("daily", "rescore", "inbox", "weekly", "portfolio")
LINK_RX = re.compile(r"(https?://[^\s<>()]+[^\s<>().,;:!?»])")


def label_skills(skill_csv: str, alts_json) -> str:
    """'verilog ou vhdl' when the offer accepts either (SKILL_ALTERNATIVES)."""
    from app.agent.common_scoring import skill_label
    alts = json.loads(alts_json) if isinstance(alts_json, str) else (alts_json or {})
    return ", ".join(skill_label(x.strip(), alts) for x in (skill_csv or "").split(","))


def inline_md(text: str) -> str:
    """Escape FIRST (contents of offers, mails and model answers are data), then **bold** and links."""
    out = html.escape(text, quote=True)
    out = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", out)
    return LINK_RX.sub(r'<a href="\1" target="_blank" rel="noopener noreferrer">\1</a>', out)


def md_sections(text: str) -> tuple[str, list[dict]]:
    """A job_pilot Markdown file → (title, [{"title", "html"}]): '## ' opens a panel, '- ' lists, blank lines split
    paragraphs. Only the few forms job_pilot writes; everything else is plain escaped text."""
    title, sections, cur, buf, items = "", [], {"title": "", "lines": []}, [], []

    def flush_par():
        if buf:
            cur["lines"].append("<p>" + " ".join(inline_md(x) for x in buf) + "</p>")
            buf.clear()

    def flush_list():
        if items:
            cur["lines"].append('<ul class="doc-list">' + "".join(f"<li>{inline_md(x)}</li>" for x in items) + "</ul>")
            items.clear()
    for line in text.splitlines():
        if line.startswith("# ") and not title:
            title = line[2:].strip()
        elif line.startswith("## "):
            flush_par()
            flush_list()
            if cur["lines"] or cur["title"]:
                sections.append(cur)
            cur = {"title": line[3:].strip(), "lines": []}
        elif line.startswith("- "):
            flush_par()
            items.append(line[2:])
        elif not line.strip():
            flush_par()
            flush_list()
        else:
            flush_list()
            buf.append(line.strip())
    flush_par()
    flush_list()
    if cur["lines"] or cur["title"]:
        sections.append(cur)
    return title, [{"title": c["title"], "html": Markup("".join(c["lines"]))} for c in sections]
_run_lock = threading.Lock()


def register(app, orch: Orchestrator) -> None:
    words = orch.schemas["words"]
    fr = {**words["ui_text"]["fr"], **words["skill_text"]["fr"]}
    # Sentences generated with figures inside (run summaries, run titles of older runs, socle tiles): translated by
    # the patterns of words.json, applied only when no exact translation exists.
    patterns = [(re.compile(a), b) for a, b in words.get("ui_patterns", {}).get("fr", [])]

    def translate(text) -> str:
        if g.get("lang") != "fr" or not isinstance(text, str) or not text:
            return text
        if text in fr:
            return fr[text]
        for rx, rep in patterns:
            text = rx.sub(rep, text)
        return text

    app.jinja_env.filters["fromjson"] = lambda v: json.loads(v) if v else {}

    def check_csrf():
        if not request.form.get("csrf") or request.form.get("csrf") != session.get("csrf"):
            abort(400)

    @app.before_request
    def prepare():
        g.lang = request.cookies.get("lang") if request.cookies.get("lang") in ("en", "fr") else "fr"   # French by default
        g.csp_nonce = secrets.token_urlsafe(16)
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)

    # ERROR_PAGE (2026-12-06, UI audit): an unknown address showed the server's bare "Not Found" page (English,
    # unstyled, no way back). 404 / 405 / 500 now answer with the app's own page; the status code is kept.
    def error_page(exc):
        code = getattr(exc, "code", None) or 500
        if request.path.startswith("/static/"):
            return exc
        allowed = getattr(exc, "valid_methods", None) if code == 405 else None
        headers = {"Allow": ", ".join(sorted(allowed))} if allowed else {}
        return render_template("job_pilot_error.html", code=code, path=request.path), code, headers

    for _code in (404, 405, 500):
        app.register_error_handler(_code, error_page)

    @app.context_processor
    def inject():
        theme = request.cookies.get("theme")
        look = request.cookies.get("look")
        return {"look": look if look in ("studio", "console") else "console","has_portfolio": bool(orch.config["portfolio"].get("repo")),
                "labels": {"app_title": "Job Pilot", "version": "v0.5", "css_file": "job_pilot_master.css"},
                "lang": g.lang, "theme": theme if theme in ("light", "dark") else "auto", "_": translate,
                "csrf": session.get("csrf"), "csp_nonce": g.csp_nonce, "error": None,
                "reasons": words["experience_reasons"], "elim": words["elimination_reasons"]}

    @app.after_request
    def security(resp):
        if g.get("demo_page"):
            resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data: https:; "
                                                       "style-src 'self' 'unsafe-inline' https:; font-src 'self' data: https:; "
                                                       "script-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
            resp.headers["X-Content-Type-Options"] = "nosniff"
            return resp
        resp.headers["Content-Security-Policy"] = ("default-src 'self'; img-src 'self' data:; style-src 'self'; "
                                                   f"script-src 'self' 'nonce-{g.get('csp_nonce', '')}'; "
                                                   "form-action 'self'; frame-ancestors 'none'")
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    def back(default: str):
        nxt = request.args.get("next") or default
        return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else default)

    @app.get("/lang/<code>")
    def set_language(code: str):
        resp = back(url_for("home"))
        if code in ("en", "fr"):
            resp.set_cookie("lang", code, max_age=365 * 86400, samesite="Lax")
        return resp

    @app.get("/theme/<code>")
    def set_theme(code: str):
        resp = back(url_for("home"))
        if code in ("studio", "console"):          # CONSOLE_LOOK (2026-12-07): the look rides on the theme route
            resp.set_cookie("look", code, max_age=365 * 86400, samesite="Lax")
        elif code in ("light", "dark"):
            resp.set_cookie("theme", code, max_age=365 * 86400, samesite="Lax")
        else:
            resp.delete_cookie("theme")
        return resp

    # ------------------------------------------------------------------ home
    @app.get("/")
    def home():
        digest = build_digest(orch.db_path, orch.config["digest"], orch.config["scoring"]["weights_version"])
        with db_connect(orch.db_path) as c:
            n = lambda sql, *a: c.execute(sql, a).fetchone()[0]  # noqa: E731
            stats = [{"value": n("SELECT COUNT(*) FROM offers"), "label": "offers seen"},
                     {"value": len(digest["top"]), "label": "kept"},
                     {"value": len(digest["review"]), "label": "to review"},
                     {"value": n("SELECT COUNT(*) FROM applications"), "label": "applications"}]
            last = c.execute("SELECT * FROM sup_runs ORDER BY created_at DESC LIMIT 1").fetchone()
            last = dict(last) if last else None
            prof = c.execute("SELECT summary FROM profile_versions ORDER BY created_at DESC LIMIT 1").fetchone()
            alerts = [dict(r) for r in c.execute("SELECT * FROM alerts WHERE seen_at IS NULL ORDER BY alert_id DESC LIMIT 30")]
            apps = [dict(r) for r in c.execute(
                "SELECT a.*, o.title, o.company, o.url, (SELECT category FROM email_events e WHERE e.application_id="
                "a.application_id ORDER BY received_at DESC LIMIT 1) AS last_mail FROM applications a JOIN offers o "
                "USING(offer_id) ORDER BY a.created_at DESC LIMIT 50")]
            briefs = [dict(r) for r in c.execute(
                "SELECT b.brief_id, b.skill, b.title, b.status, b.created_at, json_extract(b.brief, '$.done_on') AS done_on, "
                "json_extract(b.brief, '$.alternatives') AS alts, json_extract(b.brief, '$.kind') AS kind, "
                "json_extract(b.brief, '$.coverage.offers') AS covers, "
                "p.entry_id, p.status AS entry_status, "
                "p.publish_at, p.expire_at, p.error FROM project_briefs b LEFT JOIN portfolio_entries p USING(brief_id) "
                "ORDER BY b.created_at DESC LIMIT 10")]
            for br in briefs:
                br["skill"] = label_skills(br["skill"], br.pop("alts", None))
            gaps = [dict(r) for r in c.execute("SELECT skill, offers_count, covered, triggered FROM skill_gaps WHERE window_end="
                                               "(SELECT MAX(window_end) FROM skill_gaps) ORDER BY offers_count DESC LIMIT 8")]
            follow = orch.config["followup"]["after_days"]
            headline = common_board.headline(c, digest, follow, top_n=orch.config["digest"]["top_n"])
            board = common_board.board(c, follow)
        example = bool(prof and json.loads(prof[0]).get("example"))
        return render_template("job_pilot.html", headline=headline, board=board, stats=stats, digest=digest, last=last, example=example, alerts=alerts,
                               apps=apps, briefs=briefs, gaps=gaps, busy=bool(orch.busy()), msg=request.args.get("msg"))

    @app.post("/alerts/<int:alert_id>/seen")
    def alert_seen(alert_id: int):
        check_csrf()
        orch.act("agent000", "mark_alerts_seen", alert_id=alert_id)
        return redirect(url_for("home") + "#alerts")

    # ------------------------------------------------------------------ project ideas (agent007) and portfolio (agent008)
    @app.get("/briefs/<brief_id>")
    def brief_file(brief_id: str):
        with db_connect(orch.db_path) as c:
            row = c.execute("SELECT path FROM project_briefs WHERE brief_id=?", (brief_id,)).fetchone()
        path = runs_path(row[0], orch.runs_dir) if row else None
        if not path or not path.is_file():
            abort(404)
        return send_file(path, mimetype="text/plain; charset=utf-8")

    @app.post("/briefs/<brief_id>/demo")
    def brief_demo(brief_id: str):
        check_csrf()
        with db_connect(orch.db_path) as c:
            row = c.execute("SELECT json_extract(brief, '$.card.title') FROM project_briefs WHERE brief_id=?", (brief_id,)).fetchone()
        if not row:
            abort(404)
        if not row[0]:
            return redirect(url_for("brief_done", brief_id=brief_id,
                                    error="Fill in the 'Project done' sheet first: the card is made from it."))
        if orch.busy() or not _run_lock.acquire(blocking=False):
            return redirect(url_for("home", msg="A run is already in progress."))

        def work():
            try:
                orch.run("portfolio", params={"agent008": {"brief_id": brief_id}}, title=f"démo portfolio {brief_id} (interface)")
            finally:
                _run_lock.release()
        threading.Thread(target=work, daemon=True, name=f"demo-{brief_id}").start()
        return redirect(url_for("home", msg="Run started.") + "#projects")

    @app.get("/portfolio/<entry_id>/<path:name>")
    def portfolio_demo(entry_id: str, name: str):
        """Local preview of your portfolio with the card (files of the demo folder only)."""
        with db_connect(orch.db_path) as c:
            row = c.execute("SELECT demo_path FROM portfolio_entries WHERE entry_id=?", (entry_id,)).fetchone()
        if not row:
            abort(404)
        demo = runs_path(row[0], orch.runs_dir)
        if not demo:
            abort(404)
        base = demo.parent
        path = (base / name).resolve()
        if (path != base and base not in path.parents) or not path.is_file():
            abort(404)
        resp = send_file(path)
        g.demo_page = True                     # your own site: its inline styles / scripts are allowed on this route
        return resp

    @app.post("/entries/<entry_id>/publish")
    def entry_publish(entry_id: str):
        """USER_ACTIONS: your real date goes to the project (agent007), the request to the portfolio (agent008)."""
        check_csrf()
        with db_connect(orch.db_path) as c:
            row = c.execute("SELECT brief_id FROM portfolio_entries WHERE entry_id=?", (entry_id,)).fetchone()
        if not row:
            abort(404)
        try:
            orch.act("agent007", "set_done_on", brief_id=row[0], done_on=request.form.get("done_on") or "")
            orch.act("agent008", "request_publication", entry_id=entry_id, publish_at=request.form.get("publish_at", ""),
                     expire_at=request.form.get("expire_at") or None, done_on=request.form.get("done_on"))
        except ValueError as exc:
            return redirect(url_for("home", msg=str(exc)) + "#projects")
        except NotFound:
            abort(404)
        return redirect(url_for("home", msg="Publication requested: approve it on the Supervision page.") + "#projects")

    @app.post("/runs")
    def start_run():
        check_csrf()
        chain = request.form.get("chain", "daily")
        if chain not in WEB_CHAINS:
            abort(400)
        if orch.busy() or not _run_lock.acquire(blocking=False):
            return redirect(url_for("home", msg="A run is already in progress."))

        def work():
            try:
                orch.run(chain, title=f"{chain_label(chain)} (interface)")
            finally:
                _run_lock.release()

        threading.Thread(target=work, daemon=True, name=f"run-{chain}").start()
        return redirect(url_for("home", msg={"inbox": "Inbox check started.", "weekly": "Weekly analysis started."}
                                .get(chain, "Run started.")))

    @app.post("/inbox")
    def add_offer():
        check_csrf()
        try:
            orch.act("agent002", "add_manual_offer", **{k: request.form.get(k) or "" for k in
                     ("url", "title", "company", "location", "contract", "salary_text", "description")})
        except ValueError as exc:
            return redirect(url_for("home", msg=str(exc)))
        return redirect(url_for("home", msg="Offer added to the inbox."))

    # ------------------------------------------------------------------ offer detail
    @app.get("/offers/<offer_id>")
    def offer(offer_id: str):
        rows = orch.schemas["rows"]
        from app.agent import decode_row
        with db_connect(orch.db_path) as c:
            o = c.execute("SELECT * FROM offers WHERE offer_id=?", (offer_id,)).fetchone()
            if not o:
                abort(404)
            d = c.execute("SELECT * FROM experience_decisions WHERE offer_id=? ORDER BY decided_at DESC LIMIT 1",
                          (offer_id,)).fetchone()
            s = c.execute("SELECT * FROM scores WHERE offer_id=? ORDER BY scored_at DESC LIMIT 1", (offer_id,)).fetchone()
            aliases = [dict(r) for r in c.execute("SELECT * FROM offer_aliases WHERE offer_id=?", (offer_id,))]
            run = c.execute("SELECT run_id, title, status, created_at FROM sup_runs WHERE run_id=?",
                            (o["first_seen_run"],)).fetchone()
            apps = [dict(r) for r in c.execute("SELECT * FROM applications WHERE offer_id=? ORDER BY created_at DESC",
                                               (offer_id,))]
        from app.agent.common_company import company_key
        with db_connect(orch.db_path) as c:
            comp = c.execute("SELECT facts, match_confidence, updated_at FROM companies WHERE company_key=?",
                             (company_key(o["company"]),)).fetchone()
            ids = [a["application_id"] for a in apps] or [""]
            q = ",".join("?" * len(ids))
            mails = [dict(r) for r in c.execute(f"SELECT * FROM email_events WHERE application_id IN ({q}) ORDER BY received_at DESC", ids)]
            sheets = [dict(r) for r in c.execute(f"SELECT * FROM interview_sheets WHERE application_id IN ({q})", ids)]
            drafts = [dict(r) for r in c.execute(f"SELECT * FROM followup_drafts WHERE application_id IN ({q})", ids)]
            briefs = [dict(r) for r in c.execute("SELECT brief_id, skill, title, status, json_extract(brief, '$.alternatives') "
                                                 "AS alts FROM project_briefs WHERE offer_id=?", (offer_id,))]
            from app.agent.common_scoring import project_gain
            for br in briefs:                       # PROJECT_GAIN, computed now (your profile may have changed)
                br["gain"] = project_gain(c, offer_id, [x.strip() for x in br["skill"].split(",")],
                                          criteria=orch.instance["criteria"], words=orch.schemas["words"],
                                          scoring=orch.config["scoring"])
                br["skill"] = label_skills(br["skill"], br.pop("alts", None))
        company = {"facts": json.loads(comp[0]), "confidence": comp[1], "updated_at": comp[2]} if comp else None
        for sh in sheets:
            pth = runs_path(sh["path"], orch.runs_dir)
            sh["text"] = pth.read_text(encoding="utf-8") if pth and pth.is_file() else ""
        from app.agent.common_audit import package_review
        from app.agent.common_language import own_profile
        try:
            prof = load_profile(Path(orch.instance["profile_path"]))
        except (ValueError, KeyError, OSError):
            prof = None
        reqs = (decode_row(rows, "scores", s)["components"].get("requirements") if s else None) or []
        for a in apps:
            folder = orch.runs_dir / a["package_ref"]
            a["review"] = package_review(folder, reqs, prof, own_profile(orch.instance, "en"))       # CV_REVIEW: Job Pilot's review of this CV
            a["files"] = [f for f in ("cv.pdf", "letter.pdf", "package.md") if (folder / f).is_file()]
            a["package"] = (folder / "package.md").read_text(encoding="utf-8") if (folder / "package.md").is_file() else ""
        o = dict(o)
        d = decode_row(rows, "experience_decisions", d) if d else None
        s = decode_row(rows, "scores", s) if s else None
        # SK_HELLOWORK_REFERENCE: your pasted HelloWork review compared with our reading (program, read-only here)
        from app.agent.common_audit import compare_reference
        with db_connect(orch.db_path) as c:
            ref = c.execute("SELECT * FROM fit_references WHERE offer_id=?", (offer_id,)).fetchone()
        hw = None
        if ref:
            ref = decode_row(rows, "fit_references", ref)
            hw = {"ref": ref, "cmp": compare_reference({**ref, "score": ref["ref_score"]}, s["score"] if s else None,
                                                       (s or {}).get("components", {}).get("label"),
                                                       (s or {}).get("components", {}).get("requirements") or [])}
        steps = [{"name": "Collect", "state": "succeeded"},
                 {"name": "Experience filter", "state": {"keep": "succeeded", "review": "partial", "reject": "failed"}
                  .get((d or {}).get("user_override") or (d or {}).get("decision"), "pending")},
                 {"name": "Scoring", "state": ("failed" if s and s["eliminated"] else "succeeded") if s else "pending"},
                 {"name": "Application", "state": ("succeeded" if any(a["status"] != "ready" for a in apps)
                                                   else "partial") if apps else "pending"}]
        return render_template("job_pilot_page.html", o=o, d=d, s=s, aliases=aliases, steps=steps, apps=apps, company=company,
                               mails=mails, sheets=sheets, drafts=drafts, briefs=briefs, hw=hw,
                               run=dict(run) if run else None, busy=bool(orch.busy()), msg=request.args.get("msg"))

    @app.post("/offers/<offer_id>/decision")
    def offer_decision(offer_id: str):
        check_csrf()
        choice = request.form.get("choice")
        try:
            if choice in ("keep", "reject"):
                orch.act("agent003", "set_user_decision", offer_id=offer_id, choice=choice)
            elif choice == "dismiss":
                orch.act("agent002", "set_offer_status", offer_id=offer_id, status="dismissed")
            elif choice == "expired":                                  # OFFER_EXPIRY: no longer online
                orch.act("agent002", "set_offer_status", offer_id=offer_id, status="expired")
            else:
                abort(400)
        except NotFound:
            abort(404)
        return redirect(url_for("offer", offer_id=offer_id))

    @app.post("/offers/<offer_id>/hellowork")
    def offer_hellowork(offer_id: str):
        """SK_HELLOWORK_REFERENCE: your pasted HelloWork CV review (agent012 parses and keeps it). job_pilot never opens
        HelloWork itself."""
        check_csrf()
        try:
            orch.act("agent012", "set_reference", offer_id=offer_id, text=request.form.get("text") or "")
        except ValueError as exc:
            return redirect(url_for("offer", offer_id=offer_id, msg=str(exc)) + "#hellowork")
        except NotFound:
            abort(404)
        return redirect(url_for("offer", offer_id=offer_id, msg="HelloWork review saved.") + "#hellowork")

    @app.post("/offers/<offer_id>/full_text")
    def offer_full_text(offer_id: str):
        """ASK_FULL_TEXT: you paste the whole offer copied from its site (agent002 keeps it), its alert is marked seen
        (agent000) and the offer is judged again (rescore chain); a decision you took on it is kept."""
        check_csrf()
        try:
            orch.act("agent002", "set_full_text", offer_id=offer_id, text=request.form.get("text") or "")
        except ValueError:
            abort(400)
        except NotFound:
            abort(404)
        orch.act("agent000", "mark_alerts_seen", category="full_text", ref=offer_id)
        if not orch.busy() and _run_lock.acquire(blocking=False):
            def work():
                try:
                    orch.run("rescore", title=f"re-classement {offer_id} (texte complet collé)")
                finally:
                    _run_lock.release()
            threading.Thread(target=work, daemon=True, name=f"rescore-{offer_id}").start()
        return redirect(url_for("offer", offer_id=offer_id, msg="Full text saved: the offer is judged again."))

    # ------------------------------------------------------------------ applications (agent006): nothing is sent
    @app.post("/offers/<offer_id>/application")
    def start_application(offer_id: str):
        check_csrf()
        with db_connect(orch.db_path) as c:
            if not c.execute("SELECT 1 FROM offers WHERE offer_id=?", (offer_id,)).fetchone():
                abort(404)
        if orch.busy() or not _run_lock.acquire(blocking=False):
            return redirect(url_for("offer", offer_id=offer_id, msg="A run is already in progress."))
        letter = request.form.get("letter") == "1"
        language = request.form.get("language") if request.form.get("language") in ("fr", "en") else None

        def work():
            try:
                orch.run("application", params=application_params(offer_id, letter, language),
                         title=f"candidature {offer_id} (interface)")
            finally:
                _run_lock.release()

        threading.Thread(target=work, daemon=True, name=f"application-{offer_id}").start()
        return redirect(url_for("offer", offer_id=offer_id, msg="Application started."))

    @app.post("/applications/<application_id>/sent")
    def application_sent(application_id: str):
        check_csrf()
        try:
            done = orch.act("agent006", "mark_sent", application_id=application_id)
            orch.act("agent002", "set_offer_status", offer_id=done["offer_id"], status="applied")
        except NotFound:
            abort(404)
        return redirect(url_for("offer", offer_id=done["offer_id"], msg="Application marked as sent."))

    @app.get("/applications/<application_id>/<name>")
    def application_file(application_id: str, name: str):
        """Only the package files of a recorded application, only from inside app/instance/runs/."""
        if name not in ("cv.pdf", "letter.pdf", "package.md", "cv.tex", "letter.txt"):
            abort(404)
        with db_connect(orch.db_path) as c:
            row = c.execute("SELECT a.package_ref, o.company, o.title FROM applications a LEFT JOIN offers o "
                            "ON o.offer_id = a.offer_id WHERE a.application_id=?", (application_id,)).fetchone()
        if not row:
            abort(404)
        base = orch.runs_dir.resolve()
        path = (base / row[0] / name).resolve()
        if base not in path.parents or not path.is_file():
            abort(404)
        mime = {"pdf": "application/pdf"}.get(name.rsplit(".", 1)[1], "text/plain; charset=utf-8")
        try:     # PACKAGE_FILE_NAME: shown inline, saved as "CV_<Nom>_<Entreprise>_<Poste>.pdf"
            who = (load_profile(Path(orch.instance["profile_path"])).get("identity") or {}).get("full_name") or ""
        except (ValueError, KeyError):
            who = ""
        return send_file(path, mimetype=mime, download_name=download_name(name, str(who), row[1] or "", row[2] or ""))

    # ------------------------------------------------------------------ hands-on document of a project (common_tp.py)
    tp_jobs: dict[str, dict] = {}                   # brief_id → {"state", "step", "total", "error"}, this process only

    @app.post("/docs/tp/<brief_id>/make")
    def tp_make(brief_id: str):
        """TP_IN_BACKGROUND: a few minutes of writing, in a thread; the page shows where it stands."""
        check_csrf()
        _brief(brief_id)
        if any(j["state"] == "running" for j in tp_jobs.values()):
            return redirect(url_for("tp_page", brief_id=brief_id))
        job = tp_jobs[brief_id] = {"state": "running", "step": 0, "total": 0, "error": ""}
        resume = request.form.get("resume") == "1"

        def work():
            try:
                orch.act("agent007", "make_tp", brief_id=brief_id, resume=resume,
                         progress=lambda phase, step, total: job.update(phase=phase, step=step, total=total))
                job["state"] = "done"
            except Exception as exc:  # noqa: BLE001 - shown on the page
                job.update(state="failed", error=str(exc)[:300] if isinstance(exc, ValueError) else type(exc).__name__)
        threading.Thread(target=work, daemon=True, name=f"tp-{brief_id}").start()
        return redirect(url_for("tp_page", brief_id=brief_id))

    @app.get("/docs/tp/<brief_id>")
    def tp_page(brief_id: str):
        b, _offer, _path = _brief(brief_id)
        tp, job = common_tp.load_tp(orch.runs_dir, brief_id), tp_jobs.get(brief_id) or {}
        other = any(j["state"] == "running" for k, j in tp_jobs.items() if k != brief_id)
        view = {"ref": brief_id, "title": b["brief"].get("title") or b["title"], "tp": tp, "job": job, "other": other,
                "where": common_tp.progress_text(job), "kinds": common_tp.KIND_LABEL}
        if tp:
            view.update(svg=Markup(common_tp_view.wiring_svg(tp["wiring"])), note=common_tp_view.pins_note(tp), to_check=common_tp_view.to_check(tp), code_note=common_tp_view.code_note(tp),
                        missing=sum(1 for s in tp["steps"] if s.get("missing")),
                        stale=(b["brief"].get("edited_at") or "") > tp["created_at"])
        return render_template("job_pilot_tp.html", v=view)

    @app.get("/docs/tp/<brief_id>/pdf")
    def tp_pdf(brief_id: str):
        tp = common_tp.load_tp(orch.runs_dir, brief_id)
        if not tp:
            abort(404)
        return send_file(io.BytesIO(common_tp_view.tp_pdf(tp)), mimetype="application/pdf", as_attachment=True,
                         download_name=common_tp_view.pdf_name(tp))

    @app.post("/docs/tp/<brief_id>/progress")
    def tp_progress(brief_id: str):
        check_csrf()
        try:
            orch.act("agent007", "set_tp_progress", brief_id=brief_id,
                     done=[int(x) for x in request.form.getlist("done") if x.isdigit()])
        except (NotFound, ValueError):
            abort(404)
        return ("", 204) if request.form.get("quiet") else redirect(url_for("tp_page", brief_id=brief_id))

    # ------------------------------------------------------------------ edit a project idea (agent007 brief)
    def _brief(brief_id):
        with db_connect(orch.db_path) as c:
            row = c.execute("SELECT * FROM project_briefs WHERE brief_id=?", (brief_id,)).fetchone()
            if not row:
                abort(404)
            b = dict(row)
            offer = None
            if b.get("offer_id"):
                o = c.execute("SELECT offer_id, title, company, location, url FROM offers WHERE offer_id=?",
                              (b["offer_id"],)).fetchone()
                sc = c.execute("SELECT score FROM scores WHERE offer_id=? ORDER BY scored_at DESC LIMIT 1",
                               (b["offer_id"],)).fetchone()
                offer = {**dict(o), "score": sc[0] if sc else None} if o else None
        b["brief"] = json.loads(b["brief"])
        path = runs_path(b["path"], orch.runs_dir)
        if not path:
            abort(404)
        return b, offer, path

    LIST_FIELDS = ("hardware", "software", "success_criteria", "pitfalls")

    @app.get("/docs/brief/<brief_id>/edit")
    def brief_edit(brief_id: str):
        b, offer, _path = _brief(brief_id)
        ans = b["brief"]
        form = {k: ans.get(k, "") for k in ("title", "objective", "portfolio_summary", "architecture", "interview_pitch")}
        form["builds_on"] = ", ".join(ans.get("builds_on") or [])
        form["done_on"] = ans.get("done_on", "")
        from app.agent.common_projects import hw_item
        for k in LIST_FIELDS:
            form[k] = "\n".join(ans.get(k) or []) if k != "hardware" else "\n".join(
                " | ".join([d["name"], d["role"], d["specs"], d["example"], d["alternative"], "facultatif" if d["optional"] else ""]).rstrip(" |")
                for d in (hw_item(h) for h in ans.get("hardware") or []))
        form["steps"] = "\n".join(" | ".join(str(st.get(x, "")) for x in ("days", "milestone", "deliverable"))
                                   for st in ans.get("steps") or [] if isinstance(st, dict))
        doc = {"kind": "brief", "ref": brief_id, "title": ans.get("title", ""), "sections": [], "files": [],
               "offer_id": b.get("offer_id"), "edit": form, "error": request.args.get("error")}
        return render_template("job_pilot_page.html", doc=doc)

    @app.post("/docs/brief/<brief_id>/edit")
    def brief_save(brief_id: str):
        """You edit the project (agent007 owns it and rewrites the file); traced."""
        check_csrf()
        try:
            orch.act("agent007", "edit_brief", brief_id=brief_id, form=request.form.to_dict())
        except ValueError as exc:
            return redirect(url_for("brief_edit", brief_id=brief_id, error=str(exc)))
        except NotFound:
            abort(404)
        return redirect(url_for("document", kind="brief", ref=brief_id))

    # ------------------------------------------------------------------ "Projet réalisé" sheet → portfolio card (agent008)
    def _grid_titles():
        """Cards of your portfolio grid, read from the latest demo (a local copy of your public page)."""
        from app.agent.common_projects import grid_titles
        demos = sorted(orch.runs_dir.glob("*/portfolio_demo/" + orch.config["portfolio"]["file"]),
                       key=lambda x: x.stat().st_mtime)
        if not demos:
            return []
        try:
            return grid_titles(demos[-1].read_text(encoding="utf-8"), orch.config["portfolio"]["grid_marker"])
        except ValueError:
            return []

    @app.get("/docs/brief/<brief_id>/done")
    def brief_done(brief_id: str):
        b, _offer, _path = _brief(brief_id)
        ans = b["brief"]
        card = ans.get("card") or {}
        skill = b["skill"].split(",")[0].strip()
        form = {"short_name": card.get("short_name", skill.upper() if len(skill) <= 6 else skill.capitalize()),
                "domain": card.get("domain", ""), "context": card.get("context", "Seul"),
                "title": card.get("title", ans.get("title", "")), "summary": card.get("summary", ans.get("portfolio_summary", "")),
                "details_title": card.get("details_title", "Architecture"), "details": card.get("details", ans.get("architecture", "")),
                "tags": ", ".join(card.get("tags") or [x if len(x) <= 4 else x.capitalize() for x in
                                                         [skill, *(ans.get("builds_on") or [])]]),
                "link_url": card.get("link_url", ""), "link_label": card.get("link_label", "Code sur GitHub"),
                "image_alt": card.get("image_alt", ""), "categories": card.get("categories") or [],
                "position": card.get("position", "first"), "done_on": ans.get("done_on") or "",
                "figures": (card.get("figures") or []) + [{"value": "", "label": ""}] * 3, "image_file": card.get("image_file")}
        doc = {"kind": "brief", "ref": brief_id, "title": form["title"], "sections": [], "files": [],
               "offer_id": b.get("offer_id"), "done": form, "error": request.args.get("error"),
               "categories": orch.config["portfolio"].get("categories", {}), "grid": _grid_titles()}
        return render_template("job_pilot_page.html", doc=doc)

    @app.post("/docs/brief/<brief_id>/done")
    def brief_done_save(brief_id: str):
        """CARD_LIKE_YOURS: your 'Projet réalisé' sheet, kept by agent007 (its checks: real date, link, categories,
        IMAGE_SAFE); nothing is published here."""
        check_csrf()
        up = request.files.get("image")
        try:
            orch.act("agent007", "save_project_sheet", brief_id=brief_id, form=request.form.to_dict(),
                     categories=request.form.getlist("categories"),
                     figures=[(request.form.get(f"fig_value_{i}") or "", request.form.get(f"fig_label_{i}") or "")
                              for i in range(3)],
                     image=(up.filename, up.read()) if up and up.filename else None,
                     remove_image=bool(request.form.get("remove_image")))
        except ValueError as exc:
            return redirect(url_for("brief_done", brief_id=brief_id, error=str(exc)))
        except NotFound:
            abort(404)
        return redirect(url_for("home", msg="Project sheet saved: make the demo to see the card.") + "#projects")

    # ------------------------------------------------------------------ documents in the application's look
    @app.get("/docs/<kind>/<ref>")
    def document(kind: str, ref: str):
        """Package, project brief or interview sheet rendered in the job_pilot page (instead of raw text)."""
        queries = {"package": "SELECT package_ref || '/package.md', offer_id FROM applications WHERE application_id=?",
                   "brief": "SELECT path, offer_id FROM project_briefs WHERE brief_id=?",
                   "sheet": "SELECT s.path, a.offer_id FROM interview_sheets s JOIN applications a USING(application_id) "
                            "WHERE s.sheet_id=?"}
        if kind not in queries:
            abort(404)
        with db_connect(orch.db_path) as c:
            row = c.execute(queries[kind], (ref,)).fetchone()
        if not row or not row[0]:
            abort(404)
        base = orch.runs_dir.resolve()
        path = runs_path(row[0], base) if kind != "package" else (base / row[0]).resolve()
        if not path or base not in path.parents or not path.is_file():
            abort(404)
        title, sections = md_sections(path.read_text(encoding="utf-8"))
        files = []
        if kind == "package":
            files = [f for f in ("cv.pdf", "letter.pdf") if (path.parent / f).is_file()]
        offer = None
        if row[1]:
            with db_connect(orch.db_path) as c:
                o = c.execute("SELECT offer_id, title, company, location, url FROM offers WHERE offer_id=?", (row[1],)).fetchone()
            if o:
                offer = dict(o)
                if not re.match(r"https?://", offer.get("url") or ""):     # a link to the offer's site: http(s) only
                    offer["url"] = None
        hardware = None
        if kind == "brief":                         # HARDWARE_DETAIL: the hardware panel shows each item's details on hover
            from app.agent.common_projects import hw_item
            with db_connect(orch.db_path) as c:
                br = c.execute("SELECT brief FROM project_briefs WHERE brief_id=?", (ref,)).fetchone()
            hw = (json.loads(br[0]) if br and br[0] else {}).get("hardware") or []
            hardware = [hw_item(h) for h in hw] or None
        doc = {"kind": kind, "ref": ref, "title": title or path.name, "sections": sections, "files": files,
               "offer_id": row[1], "offer": offer, "when": path.stat().st_mtime, "hardware": hardware,
               "tp": bool(kind == "brief" and common_tp.load_tp(orch.runs_dir, ref))}
        return render_template("job_pilot_page.html", doc=doc)

    # ------------------------------------------------------------------ first steps (another user, 2026-11-23)
    @app.get("/setup")
    def setup():
        from app.agent.agent000_job_pilot import setup_checks
        draft = orch.instance_dir / "profile.draft.yaml"
        prof = Path(orch.instance["profile_path"])
        text = draft.read_text(encoding="utf-8") if draft.is_file() else (prof.read_text(encoding="utf-8")
                                                                         if prof.is_file() else "")
        from app.agent import common_language as cl
        en_file = next((p for p in (cl.draft_file(orch.instance_dir, "en"), cl.profile_file(orch.instance, "en")) if p.is_file()), None)
        data = {"checks": setup_checks(orch), "profile_yaml": text, "profile_en": en_file.read_text(encoding="utf-8") if en_file else "", "crit": orch.instance.get("criteria") or {},
                "families": sorted(orch.schemas["words"].get("title_families", {})), "portfolio": orch.config["portfolio"]}
        access = orch.config.get("access") or {}
        data["options"] = {"exa": bool(orch.config["sources"].get("offer_enrichment", {}).get("enabled")),
                            "render": bool(orch.config.get("render", {}).get("enabled")),
                            "allow_robots_blocked": bool(access.get("allow_robots_blocked")),
                            "restricted_sites": "\n".join(f"{x['host']} | {x.get('reason', '')}"
                                                            for x in access.get("restricted_sites") or []),
                            "blocked_challenges": "\n".join(access.get("blocked_challenges") or [])}
        return render_template("job_pilot_page.html", setup=data, msg=request.args.get("msg"),
                               error=request.args.get("error") == "1", busy=bool(orch.busy()))

    @app.post("/setup/cv")
    def setup_cv():
        check_csrf()
        up = request.files.get("cv")
        if not up or not up.filename:
            abort(400)
        try:
            r = orch.act("agent001", "import_cv", pdf=up.read())
        except (ValueError, RuntimeError) as exc:
            return redirect(url_for("setup", msg=str(exc), error=1))
        return redirect(url_for("setup", msg="Draft ready: check it below, then validate." if not r["problems"]
                                else "Draft ready, with points to fix before validating."))

    @app.post("/setup/profile")
    def setup_profile():
        check_csrf()
        try:
            lang = "en" if request.form.get("lang") == "en" else "fr"
            orch.act("agent001", "save_profile", yaml_text=request.form.get("yaml") or "", lang=lang)
        except ValueError as exc:
            return redirect(url_for("setup", msg=str(exc), error=1))
        return redirect(url_for("setup", msg="Profile saved: it is used from the next run."))

    @app.post("/setup/translate")
    def setup_translate():
        check_csrf()
        try:
            r = orch.act("agent001", "translate_profile", to="fr" if request.form.get("to") == "fr" else "en")
        except (ValueError, RuntimeError) as exc:
            return redirect(url_for("setup", msg=str(exc), error=1))
        return redirect(url_for("setup", msg=" ".join(["Traduction prête : relis-la ci-dessous, puis valide.", *r["to_check"][:6]])))

    @app.post("/setup/criteria")
    def setup_criteria():
        check_csrf()
        form = {**request.form.to_dict(), "title_families": request.form.getlist("title_families"),
                "contracts": request.form.getlist("contracts")}
        try:
            orch.act("agent000", "save_criteria", form=form)
        except ValueError as exc:
            return redirect(url_for("setup", msg=str(exc), error=1))
        return redirect(url_for("setup", msg="Search saved."))

    @app.post("/setup/options")
    def setup_options():
        check_csrf()
        try:
            orch.act("agent000", "save_options", exa=bool(request.form.get("exa")),
                     render=bool(request.form.get("render")),
                     allow_robots_blocked=bool(request.form.get("allow_robots_blocked")),
                     restricted_sites=request.form.get("restricted_sites") or "",
                     blocked_challenges=request.form.get("blocked_challenges") or "")
        except ValueError as exc:
            return redirect(url_for("setup", msg=str(exc), error=1))
        return redirect(url_for("setup", msg="Collector settings saved."))

    # ------------------------------------------------------------------ supervision
    @app.get("/standup")
    def standup():
        data = orch.store.dashboard(orch.agent_ids)
        with db_connect(orch.db_path) as c:
            last_daily = c.execute("SELECT run_id FROM source_runs ORDER BY started_at DESC LIMIT 1").fetchone()
            sources = [dict(r) for r in c.execute("SELECT * FROM source_runs WHERE run_id=? ORDER BY source_id",
                                                  (last_daily[0],))] if last_daily else []
            snap = c.execute("SELECT metrics FROM metrics_snapshots ORDER BY created_at DESC LIMIT 1").fetchone()
            fa_day = c.execute("SELECT report FROM fit_audits ORDER BY created_at DESC LIMIT 1").fetchone()
            fa_week = c.execute("SELECT report, created_at FROM fit_audits WHERE json_extract(report, '$.weekly')=1 "
                                "ORDER BY created_at DESC LIMIT 1").fetchone()
            offer_states = dict(c.execute("SELECT status, count(*) FROM offers GROUP BY status").fetchall())
        audit = {"quality": json.loads(fa_day[0])["quality"] if fa_day else None,
                 "week": {**json.loads(fa_week[0]), "date": fa_week[1][:10]} if fa_week else None}
        backup_dir = orch.db_path.parent / "backups"
        return render_template("job_pilot_standup.html", **data, sources=sources, stats=json.loads(snap[0]) if snap else None,
                               audit=audit, offer_states=offer_states,
                               backups=sv.backups(backup_dir, "job_pilot"),
                               disk=sv.disk_usage({"database": orch.db_path.parent, "runs": orch.runs_dir}))

    @app.post("/approvals/<int:approval_id>")
    def approval_decide(approval_id: int):
        check_csrf()
        try:
            orch.decide(approval_id, request.form.get("decision") == "approve")
        except (KeyError, ValueError) as exc:
            orch.store.log_event("warning", "approval_refused", f"{approval_id}: {exc}", agent_id="user")
        return redirect(url_for("standup") + "#approvals")

    @app.post("/skills/approve-all")
    def approve_all_skills():
        """APPROVE_ALL_SKILLS: only the pending skill activations (sensitive approvals stay one by one)."""
        check_csrf()
        orch.approve_all_skills()
        return redirect(url_for("standup") + "#approvals")

    @app.post("/skills/propose")
    def propose_skills():
        check_csrf()
        orch.store.propose_skill_activations()
        return redirect(url_for("standup") + "#approvals")

    @app.post("/incidents/<int:incident_id>/close")
    def incident_close(incident_id: int):
        check_csrf()
        try:
            orch.store.close_incident(incident_id, request.form.get("status", ""), request.form.get("resolution", ""))
        except (ValueError, KeyError):
            pass
        return redirect(url_for("standup"))
