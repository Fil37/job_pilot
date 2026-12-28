"""The hands-on document of a project (« Générer le document », 2026-12-28): plan and steps checked, wiring of a known
board controlled pin by pin, links that do not answer turned into a search, missing steps completed later, the pages and
the PDF. No network, no model."""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from conftest import env_vars, make_instance, make_orch, run_main  # noqa: E402

from app.agent import common_tp, common_tp_view, db_connect, load_schemas, upsert, utc_now  # noqa: E402

BRIEF = {"title": "Capteur <b> sur Nucleo", "objective": "Lire un capteur", "architecture": "Nucleo et TMP102",
         "hardware": [{"name": "Carte Nucleo", "example": "NUCLEO-F411RE"}, {"name": "Capteur de température", "example": "TMP102"}],
         "software": ["STM32CubeIDE"], "steps": []}


def links(sda="PB9", scl="PB8", ground=True):
    out = [("V+", "3V3", "alimentation"), ("SDA", sda, "I2C SDA"), ("SCL", scl, "I2C SCL")] + ([("GND", "GND", "masse")] if ground else [])
    return [{"a": "TMP102", "a_pin": a, "b": "Nucleo", "b_pin": b, "signal": s, "note": ""} for a, b, s in out]


def plan(**wiring):
    return {"goal": "La température s'affiche.", "prerequisites": ["C"], "warnings": [],
            "wiring": {"kind": "board", "center": "Nucleo", "on_board": [{"name": "LED verte", "pin": "PA5", "role": "témoin"}],
                       "links": links(), "caution": "Jamais 5 V.", **wiring},
            "files": [{"path": "main.c", "role": "programme", "step": 1}],
            "steps": [{"title": f"Étape <i>{i}", "goal": "but", "kind": "code", "minutes": 30, "result": "visible"}
                      for i in range(1, 7)],
            "docs": [{"title": "TMP102 datasheet", "publisher": "TI", "url": "https://www.ti.com/faux", "find": "registre 0"}]}


MAIN_C = "static int read_temp(void)\n{\n    int a = 0x48;\n    return a << 1;\n}\n\nint main(void)\n{\n    read_temp();\n}\n"


def step(files=True, **more):
    own = {"holes": [{"code": "    return a << 1;", "hint": "décalage"}, {"code": "int a = 0x48;", "hint": "tableau 4"}]} if files else {
        "worksheet": "R = TODO 1", "hints": ["TODO 1 : loi d'Ohm"], "answer": "R = 330 ohms"}
    return {"do": ["Écris la fonction", "Compile"], "find": [{"what": "adresse", "where": "datasheet, tableau 4"}], **own,
            "explanation": "HAL veut l'adresse décalée.", "check": {"action": "Lis la console", "expected": "20 à 25 °C"},
            "faults": [{"symptom": "rien", "cause": "adresse"}], **more}


def code(text=MAIN_C):
    return {"files": [{"path": "main.c", "step": 1, "language": "c", "code": text}]}


def answer(payload):
    """What a good model answers to each kind of question."""
    if "step_to_write" in payload:
        return step(files=bool(payload["step_files"]))
    if "plan" in payload or ("files" in payload and "steps" in payload):         # the reviewers
        return {"defects": []}
    return code() if "session" in payload else plan()


def transport_for(answers):
    """A fake model: the answers in order (a callable receives the user payload)."""
    calls = []

    def send(url, headers, body, timeout):
        n = len(calls)
        calls.append(body)
        a = answers(n, body)
        return 200, {"choices": [{"message": {"content": json.dumps(a, ensure_ascii=False)}}], "usage": {"prompt_tokens": 10, "completion_tokens": 10}}
    send.calls = calls
    return send


def project(o):
    with db_connect(o.db_path) as c:
        upsert(c, load_schemas()["rows"], "project_briefs", {"brief_id": "b_tp", "skill": "i2c", "title": BRIEF["title"], "brief": BRIEF,
               "path": str(Path(o.runs_dir) / "x" / "brief.md"), "status": "proposed", "run_id": "r", "created_at": utc_now(), "offer_id": None})
    f = Path(o.runs_dir) / "x" / "brief.md"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("# Capteur\n\n## Objectif\nLire.\n", encoding="utf-8")


def with_model(o, send):
    real = o._ctx

    def ctx(*a, **k):
        c = real(*a, **k)
        c.llm_transport = send
        return c
    o._ctx = ctx


def test_the_wiring_of_a_known_board_is_checked_pin_by_pin():
    """TP_PINOUT: a pin that is not on the board, SDA on a pin that cannot carry it, a pin used twice, a sensor without
    ground: each one is refused with its name; the Arduino name and the chip name are the same pin."""
    board = common_tp.known_board(BRIEF)
    assert board and "F411" in board["name"]
    w = plan()["wiring"]
    assert common_tp.wiring_problems(w, board) == []
    assert common_tp.wiring_problems({**w, "links": links("D14 (PB9)", "D15 / PB8")}, board) == []
    for bad, word in ((links("PB99"), "PB99"), (links("PA5"), "SDA cannot"), (links("D14 (PB8)"), "two different"),
                      (links(ground=False), "no ground")):
        probs = common_tp.wiring_problems({**w, "links": bad}, board)
        assert any(word in p for p in probs), (word, probs)
    twice = links() + [{"a": "Bouton", "a_pin": "1", "b": "Nucleo", "b_pin": "PB9", "signal": "appui"}]
    assert any("two signals" in p for p in common_tp.wiring_problems({**w, "links": twice}, board))
    can = [{"a": "MCP2551", "a_pin": "TXD", "b": "Nucleo", "b_pin": "PA12", "signal": "CAN_TX"}]
    assert any("no CAN" in p for p in common_tp.wiring_problems({**w, "links": can}, board))    # the F411 has no CAN
    assert common_tp.known_board({"hardware": [{"name": "Carte maison"}]}) is None


def test_every_known_board_is_coherent():
    """Data guard: the pins listed as buses, on-board parts or reserved exist in the pin table of their own board."""
    for b in common_tp.load_boards():
        assert b["source"].startswith("https://") and b["publisher"] and b["match"], b["name"]
        names = set(b["pins"].values())
        for word, allowed in b.get("signals", {}).items():
            assert set(allowed) <= names, (b["name"], word, set(allowed) - names)
        assert set(b.get("input_only", [])) <= names and set(b.get("reserved", {})) <= names, b["name"]


def test_the_holes_are_made_by_the_program_from_the_solution():
    """TP_HOLES: the skeleton is the solution with the named lines hidden, hints in the order of the file; a line that is not in
    the code, that is there twice, or two holes on the same line are refused."""
    files = code()["files"]
    skeleton, hints, probs = common_tp.with_holes(files, step()["holes"])
    assert probs == [] and "    // TODO 1\n    // TODO 2\n}" in skeleton and "0x48" not in skeleton and "int main(void)" in skeleton
    assert hints == ["TODO 1 : tableau 4", "TODO 2 : décalage"]
    for bad, word in (("int b;", "not found"), ("{", "several times")):
        assert word in common_tp.with_holes(files, [{"code": bad, "hint": "x"}])[2][0]
    assert "overlaps" in common_tp.with_holes(files, [{"code": "int a = 0x48;", "hint": "x"}] * 2)[2][0]
    kept = common_tp.with_holes(files, [*step()["holes"], {"code": "int b;", "hint": "x"}])       # one bad hole does not lose the step
    assert len(kept[1]) == 2 and kept[2] == []
    two = [*files, {"path": "app.py", "code": "x = 1\ny = 2\n"}]
    skeleton = common_tp.with_holes(two, [{"code": "x = 1\ny = 2", "hint": "h"}])[0]
    assert "// ===== main.c =====" in skeleton and "# TODO 1 (2 lignes)" in skeleton


def test_an_incomplete_step_is_refused():
    files = code()["files"]
    assert common_tp.step_problems(step(), files) == [] and common_tp.step_problems(step(files=False), []) == []
    assert any("holes" in p for p in common_tp.step_problems(step(holes=[]), files))
    assert any("hints" in p for p in common_tp.step_problems(step(files=False, hints=[]), []))
    assert any("answer" in p for p in common_tp.step_problems(step(files=False, answer="TODO 1"), []))
    said = {"action": "Compile", "expected": "La console affiche 'Hello Zephyr!'"}
    assert any("never prints" in p for p in common_tp.step_problems(step(check=said), files))          # real case 2026-12-28
    assert common_tp.step_problems(step(check=said), files, [{"path": "b.c", "code": 'printk("Hello Zephyr!\\n");'}]) == []
    long = [{"path": "a.py", "code": "\n".join(f"x{i} = {i}" for i in range(40))}]
    assert "TODO 1 (12 lignes)" in common_tp.with_holes(long, [{"code": "\n".join(f"x{i} = {i}" for i in range(36)), "hint": "h"}])[0]
    dts = [{"path": "a.overlay", "code": "&spi {\n" + "\n".join(f"\tp{i} = <{i}>;" for i in range(12)) + "\n};\n/* end */\n"}]
    assert "}" not in common_tp.with_holes(dts, [{"code": dts[0]["code"].split("/*")[0], "hint": "h"}])[0]       # real case: a lone brace
    build = [{"path": "CMakeLists.txt", "code": "project(a)\nfind_package(Zephyr)\n"}]
    assert any("no source file yet" in x for x in common_tp.step_problems(step(), build, kind="setup"))
    p = plan()
    p["steps"][0]["result"] = "La console affiche « Capteur prêt »"
    assert any("Capteur prêt" in x for x in common_tp.project_problems(code(), p))
    assert common_tp.step_problems([], files) and common_tp.plan_problems({"wiring": {"links": 3}, "steps": 2}, None)


def test_names_that_the_library_does_not_have_are_found():
    """TP_NAMES (real case 2026-12-28: CAN_OK, CONFIG_LIS3DH and a property odr, let through by two readings)."""
    from app.agent import common_tp_names as names
    repo = ["include/zephyr/drivers/can.h", "include/zephyr/kernel.h", "dts/bindings/sensor/st,lis3dh-i2c.yaml", "drivers/can/Kconfig.mcp2515"]
    text = {"include/zephyr/drivers/can.h": "#include <zephyr/kernel.h>\nint can_send(void);", "include/zephyr/kernel.h": "#define K_FOREVER 0\nint k_msleep(int);",
            "dts/bindings/sensor/st,lis3dh-i2c.yaml": "properties:\n  irq-gpios:\n    type: phandle-array\n"}
    files = [{"path": "src/a.c", "code": '#include <zephyr/drivers/can.h>\n#include <math.h>\n#include "a.h"\nstatic int mine(void)\n{\n  k_msleep(1);\n'
              '  dev.api(1); /* absent() */\n  return can_send() != CAN_OK ? printf("no_such()") : can_sned(K_FOREVER);\n}\n'}]
    headers, missing = names.headers_of(files, repo, text.get)
    assert missing == [] and names.unknown_names(files, headers) == [("src/a.c", "can_sned"), ("src/a.c", "CAN_OK")]
    assert names.headers_of([{"path": "a.c", "code": "#include <zephyr/nope.h>"}], repo, text.get)[1] == ["zephyr/nope.h"]
    dts = [{"path": "a.overlay", "code": '&i2c1 { a@19 { compatible = "st,lis3dh"; reg = <0x19>; odr = <100>; irq-gpios = <1>; };\n b { compatible = "st,lis9"; }; };'}]
    assert [w for _p, w in names.property_problems(dts, repo, text.get)] == ['the property "odr" does not exist for "st,lis3dh"']
    assert "st,lis9" in names.devicetree_problems(dts, repo)[0][1] and len(names.devicetree_problems(dts, repo)) == 1
    assert len(names.option_problems([{"path": "prj.conf", "code": "CONFIG_CAN_MCP2515=y\nCONFIG_LIS3DH=y\nCONFIG_I2C=y"}], repo)) == 1


def test_a_missing_field_a_late_declaration_and_an_unknown_label_are_found():
    """Same project, next version: stats.cycles, a thread function used above its definition, &led0 absent from the board."""
    from app.agent import common_tp_names as names
    head = "struct k_stats {\n uint64_t execution_cycles;\n struct { int deep; } in;\n};"
    c = [{"path": "a.c", "code": "K_THREAD_DEFINE(t, entry);\nvoid entry(void)\n{\n  struct k_stats st;\n  st.cycles = st.execution_cycles + st.in.deep;\n}\n"}]
    assert [w.split(";")[0] for _p, w in names.member_problems(c, head)] == ["struct k_stats has no field cycles (st.cycles)"]
    assert "entry is used before" in names.order_problems(c)[0][1]
    ok = {"path": "b.c", "code": "static void entry(void);\nK_THREAD_DEFINE(t, entry);\nstatic void entry(void)\n{\n  entry();\n}\n"}
    assert names.order_problems([ok]) == []
    repo = ["boards/st/n/n.dts", "dts/arm/st/s.dtsi"]
    text = {"boards/st/n/n.dts": "#include <st/s.dtsi>\n green_led: led_0 { };", "dts/arm/st/s.dtsi": "".join(f"per{i}: x@{i} {{ }};\n" for i in range(30))}
    o = [{"path": "n.overlay", "code": "/ { aliases { a = &mine; }; };\n&per1 { mine: y@1 { }; };\n&led0 { };\n"}]
    assert [w.split(" does")[0] for _p, w in names.label_problems(o, repo, text.get)] == ["&led0"]


def test_the_supply_of_each_part_is_always_to_be_checked():
    """TO_CHECK (user 2026-12-28): the document tells you to verify, even when the AI doubts nothing (real case: a 5 V CAN module at 3.3 V)."""
    tp = sample()
    first = common_tp_view.to_check(tp)
    assert "TMP102" in first[0] and "tension d'alimentation" in first[0] and "sur" in first[0] and "multimètre" in first[-1]
    tp["to_check"] = [{"what": "Résistance de tirage déjà sur le module ?", "where": "schéma du module"}]
    assert common_tp_view.to_check(tp)[-1] == "Résistance de tirage déjà sur le module ? (où : schéma du module)"
    assert common_tp_view.tp_pdf(tp)[:4] == b"%PDF"
    assert any("to_check" in p for p in common_tp.plan_problems({**plan(), "to_check": ["non"]}, None))


def test_an_example_named_by_a_step_exists(monkeypatch):
    from app.agent import common_tp_names as names
    monkeypatch.setattr(names, "_repo_files", lambda *_a: ["samples/hello_world/src/main.c"])
    said = ["west build samples/hello_world && west flash", "samples/sensor/lis3dh, puis", None]
    assert names.missing_paths(None, "a/b", said, {}) == ["samples/sensor/lis3dh"] and names.missing_paths(None, "", said, {}) == []


def test_a_step_never_needs_a_later_one():
    """EACH_STEP_BUILDS (same case): the build file of step 1 listed the sources of steps 3 to 6, main called their threads."""
    p = {**plan(), "files": []}
    late = {"path": "src/can.c", "step": 3, "code": "void can_thread(void)\n{\n}\n"}
    main = {"path": "src/main.c", "step": 2, "code": "int main(void)\n{\n    can_thread();\n}\n"}
    build = {"path": "CMakeLists.txt", "step": 1, "code": "target_sources(app PRIVATE src/can.c)"}
    probs = common_tp.project_problems({"files": [build, main, late]}, p)
    assert any("needs can_thread" in x for x in probs) and any("names can.c" in x for x in probs), probs
    assert common_tp.project_problems({"files": [{**main, "step": 3}, late]}, p) == []


def test_the_whole_project_must_hold_together():
    """TP_WHOLE (real case 2026-12-28: compute_jitter written and never called, a script never written, two main)."""
    p = plan()
    assert common_tp.project_problems(code(), p) == []
    unused = MAIN_C.replace("    read_temp();\n", "")
    assert any("read_temp is written and never called" in x for x in common_tp.project_problems(code(unused), p))
    two = {"files": [*code()["files"], {"path": "can.c", "step": 2, "code": "int main(void)\n{\n}\n"}]}
    assert any("more than once" in x for x in common_tp.project_problems(two, p))
    assert any("main.c of the plan is missing" in x for x in common_tp.project_problems({"files": [{"path": "a.py", "step": 1, "code": "x = 1"}]}, p))
    assert any("not finished" in x for x in common_tp.project_problems(code(MAIN_C + "// ...\n"), p))
    assert any("does not parse" in x for x in common_tp.project_problems({"files": [*code()["files"], {"path": "a.py", "step": 2, "code": "def f(:"}]}, p))


def test_the_document_is_written_a_failed_step_is_said_then_completed():
    """The hardware is the project's own; a link that does not answer becomes a search; a step the model cannot write is
    kept as missing, said, and written later without touching the others nor the boxes you ticked."""
    tmp = Path(tempfile.mkdtemp())
    with env_vars(DEEPSEEK_API_KEY="fake"):
        o = make_orch(tmp)
        o.startup()
        project(o)
        broken = {"on": True}

        def answers(n, body):
            payload = json.loads(body["messages"][1]["content"])
            if "verified_pinout" in payload:
                assert payload["verified_pinout"]["pins"]["D14"] == "PB9"
            return {} if broken["on"] and payload.get("step_to_write", {}).get("number") == 3 else answer(payload)
        send = transport_for(answers)
        with_model(o, send)
        seen = []
        res = o.act("agent007", "make_tp", brief_id="b_tp", progress=lambda *x: seen.append(x))
        assert res == {"steps": 6, "missing": 1} and seen[0] == ("plan", 0, 0) and ("steps", 6, 6) in seen
        tp = common_tp.load_tp(o.runs_dir, "b_tp")
        assert [h["example"] for h in tp["hardware"]] == ["NUCLEO-F411RE", "TMP102"]
        assert tp["docs"][0]["checked"] and not tp["docs"][1]["checked"] and "duckduckgo" in tp["docs"][1]["url"]
        assert tp["doubts"] is None and "0x48" in tp["steps"][0]["solution"] and "0x48" not in tp["steps"][0]["skeleton"]
        assert tp["pins_checked"] and tp["steps"][2]["missing"] and not tp["steps"][3]["missing"]
        assert send.calls[0]["model"] == load_schemas()["settings"]["defaults"]["gaps"]["tp"]["model"]
        o.act("agent007", "set_tp_progress", brief_id="b_tp", done=[1, 2, 99])
        broken["on"], before = False, len(send.calls)
        assert o.act("agent007", "make_tp", brief_id="b_tp", resume=True)["missing"] == 0
        assert len(send.calls) == before + 1                       # only the missing step
        tp = common_tp.load_tp(o.runs_dir, "b_tp")
        assert tp["done"] == [1, 2] and not any(s["missing"] for s in tp["steps"])
        o.act("agent007", "make_tp", brief_id="b_tp")
        assert len(list((Path(o.runs_dir) / "project_tp" / "archive").glob("*.json"))) == 1
        with db_connect(o.db_path) as c:
            assert c.execute("SELECT COUNT(*) FROM llm_calls WHERE purpose IN ('tp_plan', 'tp_code', 'tp_step', 'tp_review')").fetchone()[0] == len(send.calls)


def test_a_defect_found_by_the_review_is_corrected_and_an_unfinished_review_is_said():
    """The defect goes back to the writer with the first version; when the last reading still found something, the document says so."""
    for reader, doubts in ((lambda bad: bad, []), (lambda bad: True, ["main.c : adresse fausse"])):
        tmp = Path(tempfile.mkdtemp())
        with env_vars(DEEPSEEK_API_KEY="fake"):
            o = make_orch(tmp)
            assert o.config["gaps"]["tp"]["reviews"] == 0      # user 2026-12-28: the way to go, not a perfect code; readings are a choice
            o.config["gaps"]["tp"]["reviews"] = 2
            project(o)

            def answers(n, body):
                payload = json.loads(body["messages"][1]["content"])
                if "session" in payload and "step_to_write" not in payload:
                    if isinstance(payload.get("files"), list):
                        return {"defects": [{"where": "main.c", "what": "adresse fausse"}] if reader("0x99" in payload["files"][0]["code"]) else []}
                    return code() if payload.get("defects") else code(MAIN_C.replace("0x48", "0x99"))
                return answer(payload)
            with_model(o, transport_for(answers))
            o.act("agent007", "make_tp", brief_id="b_tp")
            tp = common_tp.load_tp(o.runs_dir, "b_tp")
            assert "0x48" in tp["steps"][0]["solution"] and tp["doubts"] == doubts
            assert ("adresse fausse" in common_tp_view.code_note(tp)) == bool(doubts)


def sample(kind="board"):
    p = plan(kind=kind)
    return {"brief_id": "b_tp", "title": BRIEF["title"], "goal": p["goal"], "created_at": utc_now(), "prerequisites": ["C"],
            "warnings": ["w → œ"], "hardware": [common_tp.hw_item(h) for h in BRIEF["hardware"]], "software": ["IDE"], "wiring": p["wiring"],
            "files": [], "pins_checked": True, "board": "Nucleo", "docs": [{"title": "Doc", "publisher": "TI", "url": "https://x.org/a",
            "find": "table", "checked": True}], "done": [1],
            "code": code()["files"], "doubts": [],
            "steps": [{**p["steps"][0], **step(), "skeleton": "int a = // TODO 1", "hints": ["TODO 1 : tableau 4"], "solution": "int a = 0x48;",
                       "language": "c", "file": "main.c", "missing": False}, {**p["steps"][1], "missing": True}]}


def test_the_drawing_has_every_pin_and_escapes_the_names():
    tp = sample()
    tp["wiring"]["links"] += [{"a": "Relais", "a_pin": "IN", "b": "Lampe <x>", "b_pin": "L", "signal": "commande"}]
    svg = common_tp_view.wiring_svg(tp["wiring"])
    for word in ("PB9", "PB8", "SDA", "GND", "LED verte", "Relais", "Lampe &lt;x&gt;"):
        assert word in svg, word
    assert "<x>" not in svg
    d = common_tp_view.drawing(tp["wiring"])
    assert all(0 <= s[1] <= d["width"] and 0 <= s[2] <= d["height"] for s in d["shapes"])


def test_the_pdf_keeps_the_solutions_for_the_end():
    from app.agent.common_profile import pdf_bytes_to_text
    text = " ".join(pdf_bytes_to_text(common_tp_view.tp_pdf(sample())).split())
    assert text.index("Tu vérifies") < text.index("code à trous") < text.index("Solutions") < text.index("0x48")
    assert "PB9" in text and common_tp_view.pdf_name(sample()) == "TP_capteur_b_sur_nucleo.pdf"


def test_the_flask_pages_show_the_button_then_the_document():
    from app.web.app import create_app
    tmp = Path(tempfile.mkdtemp())
    o = make_orch(tmp)
    o.startup()
    project(o)
    app = create_app(o, start=False)
    client = app.test_client()
    page = client.get("/docs/brief/b_tp").get_data(as_text=True)
    assert "Générer le document" in page and page.index("Objectif") < page.index("Générer le document")
    assert client.get("/docs/tp/b_tp/pdf").status_code == 404 and client.get("/docs/tp/nope").status_code == 404
    common_tp.save_tp(o.runs_dir, sample())
    assert "Ouvrir le document" in client.get("/docs/brief/b_tp").get_data(as_text=True)
    page = client.get("/docs/tp/b_tp").get_data(as_text=True)
    assert "Je suis bloqué" in page and "Voir la solution" in page and "<svg" in page and "Étape &lt;i&gt;1" in page
    assert "<details class=\"fold\" open" not in page and "Rédiger les étapes manquantes" in page
    assert client.get("/docs/tp/b_tp/pdf").data[:4] == b"%PDF"
    assert client.post("/docs/tp/b_tp/progress", data={"done": "2"}).status_code == 400         # csrf
    with client.session_transaction() as s:
        csrf = s["csrf"]
    assert client.post("/docs/tp/b_tp/progress", data={"csrf": csrf, "done": ["1", "2"], "quiet": "1"}).status_code == 204
    assert common_tp.load_tp(o.runs_dir, "b_tp")["done"] == [1, 2]


if __name__ == "__main__":
    run_main(globals())
