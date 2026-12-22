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


from app.agent.common_http import page_offer_text  # noqa: E402

_BODY = "<p>" + "Vous développerez des pilotes embarqués en C pour des capteurs d'image. " * 12 + "</p>"


def test_page_offer_text_keeps_the_offer_not_the_aggregator_menus():
    """PAGE_MAIN_TEXT (cas réel 2026-12-17, offre STMicro complétée depuis jobkuppler) : le menu des pays, l'en-tête
    et le pied de page du site agrégateur ne passent plus dans la description ; le texte de l'offre reste entier."""
    page = ("<html><body><header><a>Allemagne</a><a>Autriche</a></header><nav><li>Pays-Bas</li><li>Pologne</li></nav>"
            "<main><h1>Embedded Software Engineer</h1>" + _BODY + "<aside>Offres similaires</aside></main>"
            "<footer>© 2026 jobkuppler Mentions légales</footer></body></html>")
    text = page_offer_text(page)
    assert "Embedded Software Engineer" in text and "pilotes embarqués" in text
    for noise in ("Allemagne", "Pays-Bas", "Offres similaires", "Mentions légales"):
        assert noise not in text


def test_page_offer_text_prefers_the_jobposting_description():
    """La description schema.org JobPosting publiée par la page est le texte même de l'employeur : elle passe en premier."""
    page = ('<html><head><script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":'
            '"JobPosting","title":"Ingénieur","description":"' + _BODY.replace('"', '\\"') + '"}]}</script></head>'
            "<body><main><p>Menu du site</p></main></body></html>")
    text = page_offer_text(page)
    assert "pilotes embarqués" in text and "Menu du site" not in text


def test_page_offer_text_reads_a_page_without_html5_marks_as_before():
    """Une page sans <main>/<article> ni JobPosting, ou dont la zone principale est trop courte, se lit en entier comme
    avant : l'extraction ne fait jamais perdre le texte de l'offre."""
    plain = "<html><body><div>" + _BODY + "</div></body></html>"
    assert "pilotes embarqués" in page_offer_text(plain)
    short_main = "<html><body><main><p>Connexion</p></main><div>" + _BODY + "</div></body></html>"
    assert "pilotes embarqués" in page_offer_text(short_main)


def test_the_employer_site_is_tried_first_and_an_aggregator_is_kept():
    """EMPLOYER_FIRST : le site de l'employeur ou son ATS passe avant un agrégateur, sans qu'aucun candidat ne soit
    retiré (le tri est stable et l'agrégateur reste essayé en dernier)."""
    offer = {"title": "Embedded Software Engineer", "company": "STMicroelectronics France", "location": "Grenoble"}
    urls = ["https://jobkuppler.fr/emploi/1", "https://example.org/offre", "https://st.eightfold.ai/careers/job/2",
            "https://careers.stmicroelectronics.com/job/3"]
    ranked = sorted(urls, key=lambda u: se._candidate_rank(offer, u))
    assert ranked == ["https://st.eightfold.ai/careers/job/2", "https://careers.stmicroelectronics.com/job/3",
                      "https://example.org/offre", "https://jobkuppler.fr/emploi/1"]


def test_a_short_company_domain_counts_as_the_employer_site():
    """EMPLOYER_FIRST : st.com est le site de STMicroelectronics, edf.fr celui d'Électricité de France, thalesgroup.com
    celui de Thales ; un domaine sans rapport reste un candidat ordinaire."""
    assert se._candidate_rank({"company": "STMicroelectronics France"}, "https://www.st.com/careers/1") == 0
    assert se._candidate_rank({"company": "Électricité de France"}, "https://www.edf.fr/offre/2") == 0
    assert se._candidate_rank({"company": "Thales"}, "https://careers.thalesgroup.com/job/3") == 0
    assert se._candidate_rank({"company": "Thales"}, "https://example.org/job/4") == 1


def test_a_rendered_page_goes_through_the_same_offer_extraction(monkeypatch):
    """RENDER_AS_HTML : Scrapling écrit la page rendue en HTML (pas en Markdown), puis page_offer_text en retire le menu
    et le pied de page comme pour une page lue directement."""
    se._RENDERER_PREPARED = True
    seen = {}

    def fake_run(argv, capture_output=True, text=True, timeout=None):
        seen["out"] = argv[4]
        Path(argv[4]).write_text("<html><body><nav><li>Allemagne</li></nav><main>" + _BODY + "</main>"
                                 "<footer>Mentions légales</footer></body></html>", encoding="utf-8")
        return _Proc(returncode=0)

    monkeypatch.setattr(se.shutil, "which", lambda cmd: "/usr/bin/scrapling")
    monkeypatch.setattr(se.subprocess, "run", fake_run)
    ctx = SimpleNamespace(config={"render": {"enabled": True, "cmd": "scrapling"}})
    text = se._render_page(ctx, "https://x.example/job")
    assert seen["out"].endswith(".html")
    assert "pilotes embarqués" in text and "Allemagne" not in text and "Mentions légales" not in text


_OFFER = {"title": "Développeur C Embarqué (F/H)", "company": "T&S (Technology & Strategy)", "location": "Île-de-France"}
_FULL_OFFER = ("Développeur C Embarqué (F/H) — T&S (Technology & Strategy), Île-de-France. Votre mission : développer "
               "des pilotes en C sur microcontrôleurs, de la spécification à la validation sur cible. Votre profil : "
               "diplôme d'ingénieur, première expérience en logiciel embarqué, maîtrise du C et de FreeRTOS, "
               "connaissance des bus CAN et SPI. Vous serez intégré à une équipe de dix personnes. " * 2)


def test_an_aggregator_page_without_the_offer_is_not_taken_as_its_text():
    """OFFER_BODY : la page WorkMundi du 20/12 nommait le titre, l'entreprise et la région, mais ne contenait que des
    menus, des publicités et des « offres similaires ». Elle ne doit plus remplacer la description."""
    page = ("Développeur C Embarqué (F/H) — T&S (Technology & Strategy) | WorkMundi\n"
            "T&S (Technology & Strategy) · Île-de-France, France\nPubliée le 2 novembre 2026\n"
            "Prévenez-moi pour les offres comme celle-ci. Postuler — gratuit. Partager.\n"
            "Recevez gratuitement 15 minutes d'entretien réel. Créez votre compte gratuit, ajoutez votre CV.\n"
            "Offres similaires\n• STAGE - DEVELOPPEUR FULLSTACK F/H CDISCOUNT · Gironde\n"
            "• Data Engineer (F/H) - CDI · Yvelines\n" * 3)
    assert len(page) > 600
    assert not se._same_offer(_OFFER, "Développeur C Embarqué (F/H)", "https://workmundi.com/job/1", page)
    assert se._same_offer(_OFFER, "Développeur C Embarqué (F/H)", "https://ts.example/job/1", _FULL_OFFER)


def test_a_careers_page_listing_every_role_is_not_taken_as_the_offer():
    """OFFER_BODY : la page « open roles » d'un employeur cite le poste parmi 200 autres, sans le décrire."""
    offer = {"title": "Embedded Software Engineer - Robotics Middleware", "company": "Harmattan AI", "location": "Paris"}
    roles = "".join(f"• R&D\n{name}\nParis\nApply now\n" for name in
                    ("Aerodynamic Engineer", "C2 Software Engineer", "Embedded Software Engineer - Robotics Middleware",
                     "Validation Engineer", "Buyer", "Warehouse Manager", "AI Automation Engineer") * 4)
    page = "Open roles\nCareers at Harmattan AI\n" + roles + "To discuss specific mission requirements, contact us."
    assert not se._same_offer(offer, "Open roles", "https://harmattan.ai/open-roles/", page)
    assert se.AGGREGATOR_HOSTS and se._candidate_rank(_OFFER, "https://workmundi.com/job/1") == 2
