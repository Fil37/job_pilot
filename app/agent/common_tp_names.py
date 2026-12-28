"""TP_NAMES: the names used by the code really exist in the library (real case 2026-12-28: CAN_OK and the device st,lis3dh, that
two readings by the model had let through). Not a compiler: the headers included by the code are read in the official GitHub
repository, with the headers they include, and every function called or constant used that is found neither there, nor in the
project, nor in the C language is reported; so is a devicetree device without a description file, or an option without a Kconfig
entry near the drivers used. What cannot be read is not judged."""
from __future__ import annotations

import re
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from app.agent.common_tp_sources import _repo_files

C_LIKE = re.compile(r"\.(c|cpp|cc|h|hpp)$", re.I)
INCLUDE = re.compile(r'^\s*#\s*include\s*[<"]([^>"]+)[>"]', re.M)
STANDARD = set("""if for while switch return sizeof defined else do case int char void float double long short unsigned signed struct union enum
printf sprintf snprintf puts putchar memset memcpy memcmp memmove strlen strcmp strncmp strcpy strncpy strcat strstr strtol atoi abs labs fabs fabsf
sqrt sqrtf sin cos tan sinf cosf atan2 atan2f pow powf exp log logf log10 log10f floor ceil round roundf lround malloc free calloc realloc exit abort
isdigit isalpha isspace toupper tolower va_start va_end va_arg offsetof assert main NULL INT8_MAX INT16_MAX INT32_MAX INT8_MIN INT16_MIN INT32_MIN UINT8_MAX
UINT16_MAX UINT32_MAX UINT64_MAX SIZE_MAX EXIT_SUCCESS EXIT_FAILURE M_PI EOF RAND_MAX CHAR_BIT PRIu32 PRId32 PRIu64 PRIx32 PRIX32 UINT32_C EINVAL ENODEV EIO
ENOMEM EAGAIN EBUSY ETIMEDOUT ENOTSUP ENODATA EALREADY ENOENT ENETDOWN ENETUNREACH EMSGSIZE __FILE__ __LINE__ __func__ __attribute__ __asm__ asm volatile inline
static const extern typedef""".split())
MAX_HEADERS = 160


def _raw(repo: str, path: str, agent: str) -> str:
    try:
        req = urllib.request.Request(f"https://raw.githubusercontent.com/{repo}/HEAD/{path}", headers={"User-Agent": agent})
        with urllib.request.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https host
            return r.read(3_000_000).decode("utf-8", errors="replace")
    except (urllib.error.URLError, OSError, ValueError):
        return ""


def without_comments(code: str) -> str:
    code = re.sub(r"/\*.*?\*/|//[^\n]*", " ", code, flags=re.S)
    return re.sub(r'"(?:\\.|[^"\\\n])*"', '""', code)


def headers_of(files: list[dict], repo_files: list[str], read) -> tuple[str, list[str]]:
    """(text of every header reached from the code, included headers that the repository does not have)."""
    by_name: dict[str, list[str]] = {}
    for p in repo_files:
        if p.endswith((".h", ".hpp")):
            by_name.setdefault(p.rsplit("/", 1)[-1], []).append(p)
    own = {f["path"].rsplit("/", 1)[-1] for f in files}

    def find(name: str) -> str | None:
        hits = [p for p in by_name.get(name.rsplit("/", 1)[-1], []) if p.endswith("/" + name) or p == name]
        return min(hits, key=lambda p: (not re.search(r"(^|/)(include|inc)/", p, re.I), p.count("/"), len(p))) if hits else None
    wanted = list(dict.fromkeys(x for f in files for x in INCLUDE.findall(f["code"]) if x.rsplit("/", 1)[-1] not in own))
    missing = [x for x in wanted if "/" in x and not find(x)]
    todo, seen, texts = [p for x in wanted if (p := find(x))], set(), []
    for _depth in range(5):
        todo = [p for p in dict.fromkeys(todo) if p not in seen][:MAX_HEADERS - len(seen)]
        if not todo:
            break
        seen.update(todo)
        with ThreadPoolExecutor(12) as pool:
            got = list(pool.map(read, todo))
        texts += got
        todo = [p for t in got for x in INCLUDE.findall(t) if (p := find(x))]
    return "\n".join(texts), missing


def unknown_names(files: list[dict], headers: str) -> list[tuple[str, str]]:
    """[(file, name)]: functions called and constants used that neither the headers nor the project define."""
    known = set(re.findall(r"[A-Za-z_]\w*", headers)) | STANDARD
    code = {f["path"]: without_comments(f["code"]) for f in files if C_LIKE.search(f["path"])}
    everything = "\n".join(code.values())
    known |= set(re.findall(r"#\s*define\s+(\w+)", everything))
    known |= set(re.findall(r"^[A-Za-z_][\w \t*]*[ \t*](\w+)\s*\(", everything, re.M))            # functions of the project
    known |= {n for body in re.findall(r"enum\s*\w*\s*\{([^}]*)\}", everything) for n in re.findall(r"[A-Za-z_]\w*", body)}
    known |= {n for args in re.findall(r"\b[A-Z][A-Z0-9_]+\s*\(\s*(\w+)", everything) for n in [args]}      # K_MSGQ_DEFINE(name, ...)
    out = []
    for path, text in code.items():
        names = re.findall(r"(?<![.>\w])([a-z_]\w*)\s*\(", text) + re.findall(r"(?<![.>\w])([A-Z][A-Z0-9]*_[A-Z0-9_]+)\b", text)
        out += [(path, n) for n in dict.fromkeys(names) if n not in known and not n.startswith(("CONFIG_", "DT_", "_"))]
    return out


def missing_paths(ctx, repo: str, texts: list[str], cache: dict) -> list[str]:
    """The examples (samples/...) named by a text that the library does not have (real case: samples/sensor/lis3dh)."""
    files = _repo_files(ctx, repo, cache) if repo else []
    named = dict.fromkeys(p.rstrip("/.") for t in texts for p in re.findall(r"(?<![\w-])((?:samples|examples)/[\w./-]+)", str(t)))
    return [p for p in named if files and not any(f == p or f.startswith(p + "/") or f"/{p}/" in f"/{f}" for f in files)]


def _bodies(text: str) -> dict[str, str]:
    """struct name → what is between its braces (nested ones included); a name described twice keeps both."""
    out: dict[str, str] = {}
    for m in re.finditer(r"\b(?:struct|union)\s+(\w+)\s*\{", text):
        depth, i = 1, m.end()
        while depth and i < len(text) and i - m.end() < 20_000:
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        out[m[1]] = out.get(m[1], "") + text[m.end():i]
    return out


def member_problems(files: list[dict], headers: str) -> list[tuple[str, str]]:
    """A field that the structure of the variable does not have (real case: stats.cycles)."""
    code = {f["path"]: without_comments(f["code"]) for f in files if C_LIKE.search(f["path"])}
    bodies, out = _bodies(without_comments(headers) + "\n" + "\n".join(code.values())), []
    for path, text in code.items():
        kinds: dict[str, set] = {}
        for kind, var in re.findall(r"\bstruct\s+(\w+)\s*\*?\s*(?:const\s+)?(\w+)\s*(?=[;,=)\[])", text):
            kinds.setdefault(var, set()).add(kind)
        for var, field in dict.fromkeys(re.findall(r"(?<![\w.>])(\w+)(?:\[[^\]]*\])?(?:\.|->)(\w+)", text)):
            known = kinds.get(var) or set()
            if known and all(k in bodies for k in known) and (body := " ; ".join(bodies[k] for k in sorted(known))) and not re.search(rf"\b{field}\b", body):
                fields = [x for x in dict.fromkeys(re.findall(r"(\w+)\s*(?:\[[^\]]*\])?\s*;", body))][:10]
                out.append((path, f"struct {' or '.join(sorted(known))} has no field {field} ({var}.{field}); its fields: {', '.join(fields)}"))
    return out


def order_problems(files: list[dict]) -> list[tuple[str, str]]:
    """A function used in a C file above its definition, without any prototype before (nor in a header of the project)."""
    own_headers = "\n".join(without_comments(f["code"]) for f in files if re.search(r"\.(h|hpp)$", f["path"], re.I))
    out = []
    for f in files:
        if not re.search(r"\.(c|cc|cpp)$", f["path"], re.I):
            continue
        text = re.sub(r"^\s*LOG_MODULE_\w+\([^)]*\)", "", without_comments(f["code"]), flags=re.M)      # a name of log, not a use
        for m in re.finditer(r"^[A-Za-z_][\w \t*]*[ \t*](\w+)\s*\([^;{}]*\)\s*\{", text, re.M):
            first = re.search(rf"\b{m[1]}\b", text)
            line = text[text.rfind("\n", 0, first.start()) + 1:first.start()]
            declared = re.match(r"^[A-Za-z_][\w \t*]*[ \t*]$", line) and re.match(r"\s*\([^;{}]*\)\s*;", text[first.end():])
            if first.start() < m.start(1) and not declared and not re.search(rf"\b{m[1]}\s*\(", own_headers):
                out.append((f["path"], f"{m[1]} is used before it is declared: put its prototype above, or move its definition up"))
    return out


def label_problems(files: list[dict], repo_files: list[str], read) -> list[tuple[str, str]]:
    """&label of an overlay that neither the board (its .dts and what it includes) nor the overlay defines (real case: &led0)."""
    out = []
    for f in files:
        board = f["path"].rsplit("/", 1)[-1].removesuffix(".overlay")
        start = [p for p in repo_files if p.startswith("boards/") and p.endswith(f"/{board}.dts")]
        if not f["path"].endswith(".overlay") or not start:
            continue
        text, todo, seen = "", start[:1], set()
        while todo and len(seen) < 40:
            p = todo.pop()
            if p in seen:
                continue
            seen.add(p)
            t = read(p)
            text += t
            for x in INCLUDE.findall(t):
                todo += [q for q in repo_files if q.endswith("/" + x) and q.endswith((".dtsi", ".dts"))][:1]
        code = without_comments_only(f["code"])
        known = set(re.findall(r"(\w+)\s*:\s*[\w,@-]+\s*(?:@[\w,]+\s*)?\{", text + code)) | set(re.findall(r"(\w+):", text + code))
        if len(known) < 20:
            continue
        for label in dict.fromkeys(re.findall(r"^\s*&(\w+)\s*\{", code, re.M) + re.findall(r"=\s*&(\w+)\s*;", code)):
            if label not in known:
                near = sorted(k for k in known if k[:3] == label[:3] or label.rstrip("0123456789") in k)[:6]
                out.append((f["path"], f"&{label} does not exist on the board {board}" + (f"; close names: {', '.join(near)}" if near else "")))
    return out


def devicetree_problems(files: list[dict], repo_files: list[str]) -> list[tuple[str, str]]:
    bindings = {p.rsplit("/", 1)[-1].removesuffix(".yaml") for p in repo_files if "/bindings/" in p and p.endswith(".yaml")}
    if not bindings:
        return []
    out = []
    for f in files:
        if f["path"].endswith((".overlay", ".dts")):
            for c in re.findall(r'compatible\s*=\s*"([^"]+)"', f["code"]):
                if not any(b == c or b.startswith(c + "-") for b in bindings):
                    part = re.split(r"[,-]", c)[-1]
                    near = sorted(b for b in bindings if b.startswith(c.split(",")[0] + ",") and b.split(",")[-1][:3] == part[:3])[:6]
                    out.append((f["path"], f'the device "{c}" has no description in the library' + (f"; existing ones: {', '.join(near)}" if near else "")))
    return out


DT_COMMON = {"compatible", "reg", "status", "label", "interrupts", "interrupt-parent", "interrupts-extended", "reg-names", "#address-cells", "#size-cells",
             "dmas", "dma-names", "clocks", "clock-names", "clock-frequency", "pinctrl-0", "pinctrl-1", "pinctrl-names", "spi-max-frequency", "duplex",
             "frame-format", "spi-cpol", "spi-cpha", "wakeup-source", "zephyr,deferred-init", "supply-gpios"}


def property_problems(files: list[dict], repo_files: list[str], read) -> list[tuple[str, str]]:
    """Properties given to a device that its description (and the descriptions it includes) does not have."""
    yaml = {p.rsplit("/", 1)[-1]: p for p in repo_files if "/bindings/" in p and p.endswith((".yaml", ".yml"))}
    out = []
    for f in files:
        if not f["path"].endswith((".overlay", ".dts")):
            continue
        for block in re.findall(r"\{([^{}]*compatible[^{}]*)\}", without_comments_only(f["code"])):
            c = re.search(r'compatible\s*=\s*"([^"]+)"', block)
            todo = [n for n in yaml if c and (n == f"{c[1]}.yaml" or n.startswith(c[1] + "-"))]
            text, seen = "", set()
            while todo and len(seen) < 15:
                n = todo.pop()
                if n in yaml and n not in seen:
                    seen.add(n)
                    t = read(yaml[n])
                    text += t
                    todo += re.findall(r"[\w,.-]+\.yaml", t)
            names = set(re.findall(r"^\s{2,}([\w,#-]+):", text, re.M))
            if not names:
                continue
            for prop in re.findall(r"(?:^|;)\s*([\w,#-]+)\s*(?==|;)", block):
                if prop not in names | DT_COMMON:
                    out.append((f["path"], f'the property "{prop}" does not exist for "{c[1]}"'))
    return out


def option_problems(files: list[dict], repo_files: list[str]) -> list[tuple[str, str]]:
    """An option named after a component (CONFIG_LIS3DH) that has no Kconfig of its own in the library."""
    kconfig = [p.lower() for p in repo_files if "kconfig" in p.lower() and not p.startswith(("boards/", "samples/", "tests/"))] + [p.lower() for p in repo_files if "/drivers/" in "/" + p]
    out = []
    for f in files:
        if f["path"].endswith(".conf"):
            for opt in re.findall(r"^\s*CONFIG_(\w+)\s*=", f["code"], re.M):
                for part in re.findall(r"(?<![A-Z])(?!SHA|AES|CRC|UTF|IEEE|ARM)[A-Z]{2,}(?:\d+[A-Z]+[A-Z0-9]*|\d{2,})", opt):
                    if not any(part.lower() in p for p in kconfig):
                        out.append((f["path"], f"CONFIG_{opt}: no driver of the library is named {part.lower()}; the device is served by another "
                                               "driver (often enabled by its devicetree node alone): use its real option or remove the line"))
    return out


def without_comments_only(code: str) -> str:
    return re.sub(r"/\*.*?\*/|//[^\n]*", " ", code, flags=re.S)


def name_defects(ctx, repo: str, files: list[dict], cache: dict) -> list[dict]:
    """The defects to correct, in the form of a review. [] when everything exists. What needs the library is not judged when its
    repository cannot be read."""
    found = order_problems(files)
    repo_files = _repo_files(ctx, repo, cache) if repo else []
    texts = cache.setdefault("texts", {})

    def read(path: str) -> str:
        if (repo, path) not in texts:
            texts[repo, path] = _raw(repo, path, ctx.config["http"]["user_agent"])
        return texts[repo, path]
    if repo_files:
        found += devicetree_problems(files, repo_files) + option_problems(files, repo_files)
        found += property_problems(files, repo_files, read) + label_problems(files, repo_files, read)
        headers, missing = headers_of(files, repo_files, read)
        if len(headers) > 20_000:                  # nothing is judged on a library that was not really read
            found += [("#include", f"the header {x} does not exist in {repo}") for x in missing]
            found += member_problems(files, headers)
            found += [(p, f"{n} does not exist in the headers of {repo} included by this project: use the real name, or the header "
                          "that declares it") for p, n in unknown_names(files, headers)]
    return [{"where": p, "what": w} for p, w in found][:20]
