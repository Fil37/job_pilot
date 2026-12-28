"""How the hands-on document (common_tp.py) is shown: the wiring drawing (one list of shapes, drawn as SVG on the pages
and in the PDF) and the PDF. In the PDF the code with holes and the solutions come at the end, on their own pages, so
that they are not seen by accident. No model, no network."""
from __future__ import annotations

import re
import textwrap
from html import escape
from pathlib import Path

from app.agent import fold
from app.agent.common_tp import GROUND, KIND_LABEL, POWER

INK, SOFT, BOX, HUB = "#1c2733", "#5b6875", "#f3f5f8", "#e3f1ea"
WIRES = ("#1f6fb2", "#b8860b", "#7a3fa0", "#0f8a7e", "#c2571a", "#4a6b1f", "#a83268", "#4b5bbd")
WIDTH, ROW, SIZE = 920, 30, 13


def _wire_colour(link: dict, seen: dict) -> str:
    text = f"{link['a_pin']} {link['b_pin']} {link['signal']}"
    if GROUND.search(text):
        return "#222222"
    if POWER.search(f"{link['a_pin']} {link['b_pin']}"):
        return "#c62828"
    return seen.setdefault(fold(link["signal"]), WIRES[len(seen) % len(WIRES)])


def _fit(text: str, width: float, size: float = SIZE) -> str:
    n = max(4, int(width / (size * 0.58)))
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n - 1].rstrip() + "…"


def drawing(wiring: dict) -> dict:
    """{"width", "height", "shapes"}: the board (or central block) in the middle with the pins used, each component on a
    side in front of its own pins, one coloured wire per link; the links that do not touch the board are drawn below."""
    shapes, seen = [], {}
    center = fold(wiring["center"])
    groups: dict[str, list] = {}
    others: dict[tuple, list] = {}
    for x in wiring["links"]:
        a, b = fold(x["a"]), fold(x["b"])
        if a == center and b != center:
            x = {**x, "a": x["b"], "a_pin": x["b_pin"], "b": x["a"], "b_pin": x["a_pin"]}
        elif b != center:
            others.setdefault((x["a"], x["b"]), []).append(x)
            continue
        groups.setdefault(x["a"], []).append(x)
    sides, load = {"left": [], "right": []}, {"left": 0, "right": 0}
    for name, links in sorted(groups.items(), key=lambda g: -len(g[1])):
        side = "left" if load["left"] <= load["right"] else "right"
        sides[side].append((name, links))
        load[side] += len(links) + 2
    box, hub_x, hub_w = 195, 345, 230

    def rect(x, y, w, h, fill):
        shapes.append(("rect", x, y, w, h, fill))

    def text(x, y, t, width, anchor="start", bold=False, colour=INK, size=SIZE):
        shapes.append(("text", x, y, _fit(t, width, size), anchor, bold, colour, size))
    top, bottom = 20, 20
    hub_top = top
    rect_at = len(shapes)
    text(WIDTH / 2, hub_top + 24, wiring["center"], hub_w - 16, "middle", True, size=14)
    start = hub_top + 44
    for side, x0 in (("left", 10), ("right", WIDTH - 10 - box)):
        y = start
        for name, links in sides[side]:
            h = 32 + ROW * len(links)
            rect(x0, y, box, h, BOX)
            text(x0 + box / 2, y + 20, name, box - 16, "middle", True)
            for i, link in enumerate(links):
                ly = y + 32 + ROW * i + ROW / 2 - 4
                c = _wire_colour(link, seen)
                if side == "left":
                    x1, x2 = x0 + box, hub_x
                    text(x1 - 8, ly + 4, link["a_pin"], box - 16, "end")
                    text(hub_x + 8, ly + 4, link["b_pin"], hub_w / 2 - 12)
                else:
                    x1, x2 = hub_x + hub_w, x0
                    text(x0 + 8, ly + 4, link["a_pin"], box - 16)
                    text(hub_x + hub_w - 8, ly + 4, link["b_pin"], hub_w / 2 - 12, "end")
                shapes.append(("line", x1, ly, x2, ly, c, 2.4))
                text((x1 + x2) / 2, ly - 5, link["signal"], x2 - x1 - 8, "middle", colour=c, size=11)
            y += h + 16
        bottom = max(bottom, y)
    y = max(bottom, start)
    used = [c for c in wiring.get("on_board") or [] if c.get("name")]
    if used:
        text(WIDTH / 2, y + 8, "Déjà sur la carte", hub_w - 16, "middle", True, SOFT, 11)
        y += 14
        for c in used[:8]:
            text(WIDTH / 2, y + 12, c["name"] + (f" : {c['pin']}" if c.get("pin") else ""), hub_w - 12, "middle", size=11)
            y += 17
        y += 8
    shapes.insert(rect_at, ("rect", hub_x, hub_top, hub_w, y - hub_top, HUB))
    y += 24
    for (a, b), links in others.items():
        h = 32 + ROW * len(links)
        for x0, name in ((120, a), (WIDTH - 120 - box, b)):
            rect(x0, y, box, h, BOX)
            text(x0 + box / 2, y + 20, name, box - 16, "middle", True)
        for i, link in enumerate(links):
            ly = y + 32 + ROW * i + ROW / 2 - 4
            c = _wire_colour(link, seen)
            x1, x2 = 120 + box, WIDTH - 120 - box
            text(x1 - 8, ly + 4, link["a_pin"], box - 16, "end")
            text(x2 + 8, ly + 4, link["b_pin"], box - 16)
            shapes.append(("line", x1, ly, x2, ly, c, 2.4))
            text((x1 + x2) / 2, ly - 5, link["signal"], x2 - x1 - 8, "middle", colour=c, size=11)
        y += h + 16
    return {"width": WIDTH, "height": round(y), "shapes": shapes}


def wiring_svg(wiring: dict) -> str:
    d = drawing(wiring)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {d["width"]} {d["height"]}" width="{d["width"]}" '
           f'height="{d["height"]}" role="img" aria-label="{escape("Schéma de câblage : " + wiring["center"])}" '
           'font-family="Inter, DejaVu Sans, Arial, sans-serif">',
           f'<rect width="{d["width"]}" height="{d["height"]}" fill="#ffffff"/>']
    for s in d["shapes"]:
        if s[0] == "rect":
            out.append(f'<rect x="{s[1]}" y="{s[2]}" width="{s[3]}" height="{s[4]}" rx="8" fill="{s[5]}" stroke="#8793a0"/>')
        elif s[0] == "line":
            out.append(f'<line x1="{s[1]}" y1="{s[2]}" x2="{s[3]}" y2="{s[4]}" stroke="{s[5]}" stroke-width="{s[6]}"/>'
                       + "".join(f'<circle cx="{x}" cy="{s[2]}" r="3.5" fill="{s[5]}"/>' for x in (s[1], s[3])))
        else:
            out.append(f'<text x="{s[1]}" y="{s[2]}" text-anchor="{s[4]}" font-size="{s[7]}" fill="{s[6]}"'
                       + (' font-weight="700"' if s[5] else "") + f">{escape(s[3])}</text>")
    return "".join(out) + "</svg>"


# =========================================================================== PDF
FONTS = Path("/usr/share/fonts/truetype/dejavu")


def tp_pdf(tp: dict) -> bytes:
    """The document as a PDF (pure Python: the online server has no LaTeX)."""
    from fpdf import FPDF
    unicode_font = (FONTS / "DejaVuSans.ttf").is_file()

    class Doc(FPDF):
        def footer(self):
            self.set_y(-12)
            self.set_font(sans, size=8)
            self.set_text_color(110)
            self.cell(0, 6, f"{self.page_no()} / {{nb}}", align="C")
            self.set_text_color(0)
    pdf = Doc(format="A4")
    sans, mono = "Helvetica", "Courier"
    if unicode_font:
        sans, mono = "sans", "mono"
        pdf.add_font("sans", "", FONTS / "DejaVuSans.ttf")
        pdf.add_font("sans", "B", FONTS / "DejaVuSans-Bold.ttf")
        pdf.add_font("mono", "", FONTS / "DejaVuSansMono.ttf")

    def clean(t) -> str:
        t = str(t or "").replace("\t", "    ")
        return t if unicode_font else t.replace("œ", "oe").replace("…", "...").replace("→", "->").encode(
            "latin-1", "replace").decode("latin-1")
    pdf.set_title(clean(f"TP : {tp['title']}"))
    pdf.set_margins(16, 15, 16)
    pdf.set_auto_page_break(True, 16)
    pdf.add_page()

    def para(t, size=10, bold=False, colour=0, indent=0, gap=1.5, link=""):
        pdf.set_font(sans, "B" if bold else "", size)
        pdf.set_text_color(*(colour if isinstance(colour, tuple) else (colour,)))
        pdf.set_x(pdf.l_margin + indent)
        pdf.multi_cell(pdf.epw - indent, size * 0.5, clean(t), align="L", new_x="LMARGIN", new_y="NEXT", link=link)
        pdf.set_text_color(0)
        pdf.ln(gap)

    def heading(t, size=13):
        if pdf.get_y() > pdf.h - 45:               # never a title alone at the bottom of a page
            pdf.add_page()
        pdf.ln(2)
        para(t, size, True, (20, 80, 60))

    def bullets(items, sign="•"):
        for n, t in enumerate(items, 1):
            para(f"{n}. {t}" if sign == "1" else f"{sign if unicode_font else '-'} {t}", indent=3, gap=0.8)
        pdf.ln(1)

    def table(head, lines, widths):
        pdf.set_font(sans, size=8.5)
        pdf.set_fill_color(255)
        with pdf.table(col_widths=widths, line_height=4.6, text_align="LEFT", padding=1) as t:
            for row in [head, *lines]:
                r = t.row()
                for c in row:
                    r.cell(clean(c) or " ")
        pdf.ln(3)

    def code(t):
        pdf.set_font(mono, size=7.8)
        pdf.set_fill_color(243, 245, 248)
        room = int((pdf.epw - 3) / pdf.get_string_width("m"))
        for line in clean(t).splitlines() or [""]:
            for part in textwrap.wrap(line, room, drop_whitespace=False, subsequent_indent="    ") or [""]:
                pdf.cell(pdf.epw, 3.9, part, fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)

    def colour(value):
        return tuple(int(value[i:i + 2], 16) for i in (1, 3, 5))
    para(f"TP : {tp['title']}", 17, True, gap=3)
    para(tp["goal"], 11, gap=3)
    if tp["warnings"]:
        heading("À savoir avant de commencer", 12)
        bullets(tp["warnings"])
    if tp["prerequisites"]:
        heading("Prérequis")
        bullets(tp["prerequisites"])
    if tp["hardware"]:
        heading("Matériel")
        table(["Élément", "Rôle", "Référence", "Si tu ne l'as pas"],
              [[h["name"] + (" (facultatif)" if h["optional"] else ""), h["role"], h["example"], h["alternative"]]
               for h in tp["hardware"]], (24, 30, 18, 28))
    if tp["software"]:
        heading("Logiciels")
        bullets(tp["software"])
    w = tp["wiring"]
    heading("Schéma de câblage" if w["kind"] == "board" else "Schéma d'ensemble")
    d = drawing(w)
    scale = min(pdf.epw / d["width"], (pdf.h - 60) / d["height"])
    if pdf.get_y() + d["height"] * scale > pdf.h - 18:
        pdf.add_page()
    x0, y0 = pdf.l_margin + (pdf.epw - d["width"] * scale) / 2, pdf.get_y()
    pdf.set_auto_page_break(False)
    for s in d["shapes"]:
        if s[0] == "rect":
            pdf.set_fill_color(*colour(s[5]))
            pdf.set_draw_color(135, 147, 160)
            pdf.set_line_width(0.2)
            pdf.rect(x0 + s[1] * scale, y0 + s[2] * scale, s[3] * scale, s[4] * scale, style="DF")
        elif s[0] == "line":
            pdf.set_draw_color(*colour(s[5]))
            pdf.set_line_width(s[6] * scale)
            pdf.line(x0 + s[1] * scale, y0 + s[2] * scale, x0 + s[3] * scale, y0 + s[4] * scale)
        else:
            pdf.set_font(sans, "B" if s[5] else "", s[7] * scale * 72 / 25.4)
            pdf.set_text_color(*colour(s[6]))
            t = clean(s[3])
            shift = {"start": 0, "middle": 0.5, "end": 1}[s[4]] * pdf.get_string_width(t)
            pdf.text(x0 + s[1] * scale - shift, y0 + s[2] * scale, t)
    pdf.set_draw_color(120)
    pdf.set_line_width(0.2)
    pdf.set_text_color(0)
    pdf.set_auto_page_break(True, 16)
    pdf.set_xy(pdf.l_margin, y0 + d["height"] * scale + 3)
    table(["De", "Broche", "Vers", "Broche", "Signal", "Note"],
          [[x["a"], x["a_pin"], x["b"], x["b_pin"], x["signal"], x.get("note") or ""] for x in w["links"]],
          (20, 14, 20, 14, 16, 22))
    para(pins_note(tp), 9, colour=90)
    if to_check(tp):
        para("À vérifier avant de brancher" if tp["wiring"]["kind"] == "board" else "À vérifier", 11, colour=(150, 80, 0))
        bullets(to_check(tp))
    if w.get("caution"):
        para("Attention : " + w["caution"], bold=True)
    heading("Documentation")
    for x in tp["docs"]:
        para(x["title"] + (f" ({x['publisher']})" if x["publisher"] else "") + ("" if x["checked"] else " : recherche à faire"),
             bold=True, gap=0)
        para(x["find"], indent=3, gap=0)
        para(x["url"], 8, colour=(20, 80, 160), indent=3, link=x["url"])
    if code_note(tp):
        para(code_note(tp), 9, colour=(150, 80, 0))
    for i, s in enumerate(tp["steps"], 1):
        heading(f"[  ]  Étape {i} : {s['title']}")
        para(" · ".join(x for x in (KIND_LABEL.get(s["kind"]), f"environ {s['minutes']} min" if s.get("minutes") else "",
                                    f"fichier {s['file']}" if s.get("file") else "") if x), 8.5, colour=90)
        para(s["goal"])
        if s.get("missing"):
            para("Cette étape n'a pas pu être rédigée. Résultat attendu : " + s["result"])
            continue
        para("À faire", bold=True, gap=0.5)
        bullets(s["do"], "1")
        table(["Ce que tu dois trouver", "Où chercher"], [[x["what"], x["where"]] for x in s["find"]], (50, 50))
        para("Tu vérifies : " + s["check"]["action"], bold=True, gap=0.5)
        para("Résultat attendu : " + s["check"]["expected"])
        for x in s.get("sources") or []:
            para("Source : " + (x["title"] or x["url"]), 8, colour=(20, 80, 160), gap=0, link=x["url"])
        pdf.ln(1.5)
        if s["faults"]:
            table(["Si ça ne marche pas", "Cause probable"], [[x["symptom"], x["cause"]] for x in s["faults"]], (45, 55))
    ready = [(i, s) for i, s in enumerate(tp["steps"], 1) if not s.get("missing")]
    for title, body in (("Aide : le code à trous", "skeleton"), ("Solutions", "solution")):
        pdf.add_page()
        para(title, 16, True, gap=3)
        for i, s in ready:
            heading(f"Étape {i} : {s['title']}", 11)
            code(s[body])
            if body == "skeleton":
                bullets(s["hints"])
            else:
                para(s["explanation"])
    return bytes(pdf.output())


def code_note(tp: dict) -> str:
    """What is known of the code: read again by the model, never compiled by the program."""
    if not tp.get("code"):
        return ""
    names = " Noms introuvables dans la bibliothèque, à corriger : " + " / ".join(tp["names"][:5]) if tp.get("names") else ""
    if tp.get("doubts") == []:
        return "Le code a été relu en entier sans défaut trouvé, mais il n'a pas été compilé : la vérification de chaque étape reste nécessaire." + names
    if tp.get("doubts"):
        return ("Le code a été relu puis corrigé, et il n'a pas été compilé. Points corrigés en dernier, à surveiller quand tu "
                "vérifies : " + " / ".join(tp["doubts"][:5]) + names)
    return ("Ce code montre le chemin : il n'a pas été compilé ni relu en entier, il peut contenir des erreurs à corriger en vérifiant "
            "chaque étape.") + names


def pdf_name(tp: dict) -> str:
    return "TP_" + (re.sub(r"[^a-z0-9]+", "_", fold(tp["title"])).strip("_")[:60] or "projet") + ".pdf"


def to_check(tp: dict) -> list[str]:
    """TO_CHECK (user 2026-12-28: « si tu n'es pas sûr, dis-moi de vérifier, surtout le matériel »): before any power. The supply of each
    wired part is always listed, by the program: the AI's voltage is never presented as proven. Then what the AI itself doubts."""
    w, out, parts = tp["wiring"], [], {}
    if w["kind"] == "board":
        for x in w["links"]:
            for name, pin, other in ((x["a"], x["a_pin"], x["b_pin"]), (x["b"], x["b_pin"], x["a_pin"])):
                if fold(name) != fold(w["center"]):
                    supply = parts.setdefault(name, [])
                    text = f"{pin} {other} {x['signal']}"
                    if POWER.search(text) and not GROUND.search(text):
                        supply.append(f"{pin} sur {other}")
        for name, supply in parts.items():
            plan = f"le schéma met {', '.join(dict.fromkeys(supply))}" if supply else "le schéma ne montre pas son alimentation"
            out.append(f"{name} : {plan}. Vérifie sur la documentation du module exact que tu as acheté sa tension d'alimentation, la tension "
                       "acceptée par ses broches de signal et l'ordre de ses broches.")
        out.append("Avant de brancher : câble carte débranchée, puis contrôle au multimètre qu'il n'y a pas de court-circuit entre "
                   "l'alimentation et la masse.")
    return out + [f"{x['what']} (où : {x['where']})" for x in tp.get("to_check") or []]


def pins_note(tp: dict) -> str:
    if tp["wiring"]["kind"] != "board":
        return "Rien à câbler à la main ici : le schéma montre les blocs et ce qui passe entre eux."
    if tp.get("pins_checked"):
        return (f"Les broches de la carte {tp['board']} ont été contrôlées par le programme sur son brochage officiel. "
                "Le brochage des composants, lui, se vérifie sur leur documentation avant de mettre sous tension.")
    if tp.get("board"):
        return (f"Pour la carte {tp['board']}, le programme connaît seulement les composants déjà dessus. Vérifie les autres "
                "broches sur son manuel avant de mettre sous tension.")
    return ("Le programme ne connaît pas cette carte : ce brochage vient de l'IA. Vérifie chaque broche sur le document "
            "officiel avant de mettre sous tension.")
