"""Zero-cost DOCX Office Math (OMML) to LaTeX/Markdown extractor (stdlib only)."""

from __future__ import annotations

from io import BytesIO
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

_DOCUMENT_XML = "word/document.xml"
_MATH_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_PLACEHOLDER_PREFIX = "DOCINTELMATH"
_PLACEHOLDER_SUFFIX = "END"

_OOXML_NAMESPACES = {
    "w": _WORD_NS,
    "m": _MATH_NS,
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
}

# Map common Unicode math/Greek characters to LaTeX commands.
_UNICODE_LATEX: dict[str, str] = {
    # Lowercase Greek
    "α": r"\alpha", "β": r"\beta", "γ": r"\gamma", "δ": r"\delta",
    "ε": r"\varepsilon", "ϵ": r"\epsilon", "ζ": r"\zeta", "η": r"\eta",
    "θ": r"\theta", "ϑ": r"\vartheta", "ι": r"\iota", "κ": r"\kappa",
    "λ": r"\lambda", "μ": r"\mu", "ν": r"\nu", "ξ": r"\xi",
    "π": r"\pi", "ϖ": r"\varpi", "ρ": r"\rho", "ϱ": r"\varrho",
    "ς": r"\varsigma", "σ": r"\sigma", "τ": r"\tau", "υ": r"\upsilon",
    "φ": r"\varphi", "ϕ": r"\phi", "χ": r"\chi", "ψ": r"\psi", "ω": r"\omega",
    # Uppercase Greek
    "Γ": r"\Gamma", "Δ": r"\Delta", "Θ": r"\Theta", "Λ": r"\Lambda",
    "Ξ": r"\Xi", "Π": r"\Pi", "Σ": r"\Sigma", "Υ": r"\Upsilon",
    "Φ": r"\Phi", "Ψ": r"\Psi", "Ω": r"\Omega",
    # Operators & relations
    "∑": r"\sum", "∏": r"\prod", "∐": r"\coprod",
    "∫": r"\int", "∬": r"\iint", "∭": r"\iiint", "∮": r"\oint",
    "√": r"\sqrt", "∂": r"\partial", "∇": r"\nabla", "∞": r"\infty",
    "±": r"\pm", "∓": r"\mp", "×": r"\times", "÷": r"\div", "·": r"\cdot",
    "∗": r"\ast", "⋆": r"\star", "∘": r"\circ", "∙": r"\bullet",
    "⊕": r"\oplus", "⊗": r"\otimes", "⊙": r"\odot", "⊖": r"\ominus",
    "≤": r"\le", "≥": r"\ge", "≠": r"\ne", "≈": r"\approx", "≡": r"\equiv",
    "∼": r"\sim", "≃": r"\simeq", "≅": r"\cong", "∝": r"\propto",
    "≪": r"\ll", "≫": r"\gg", "≺": r"\prec", "≻": r"\succ",
    "∈": r"\in", "∉": r"\notin", "∋": r"\ni",
    "⊂": r"\subset", "⊃": r"\supset", "⊆": r"\subseteq", "⊇": r"\supseteq",
    "∪": r"\cup", "∩": r"\cap", "⋃": r"\bigcup", "⋂": r"\bigcap",
    "∅": r"\emptyset", "∖": r"\setminus",
    "∀": r"\forall", "∃": r"\exists", "∄": r"\nexists", "¬": r"\neg",
    "∧": r"\wedge", "∨": r"\vee", "⊥": r"\perp", "∥": r"\parallel",
    # Arrows
    "→": r"\to", "←": r"\leftarrow", "↔": r"\leftrightarrow",
    "⇒": r"\Rightarrow", "⇐": r"\Leftarrow", "⇔": r"\Leftrightarrow",
    "↦": r"\mapsto", "↑": r"\uparrow", "↓": r"\downarrow",
    "⟶": r"\longrightarrow", "⟵": r"\longleftarrow", "⟹": r"\Longrightarrow",
    # Dots & misc
    "…": r"\ldots", "⋯": r"\cdots", "⋮": r"\vdots", "⋱": r"\ddots",
    "′": "'", "″": "''", "−": "-", "–": "-", "‐": "-",
    "⟨": r"\langle", "⟩": r"\rangle", "⌈": r"\lceil", "⌉": r"\rceil",
    "⌊": r"\lfloor", "⌋": r"\rfloor", "‖": r"\|",
    "ℕ": r"\mathbb{N}", "ℤ": r"\mathbb{Z}", "ℚ": r"\mathbb{Q}",
    "ℝ": r"\mathbb{R}", "ℂ": r"\mathbb{C}",
    "ℓ": r"\ell", "ℏ": r"\hbar", "ℜ": r"\Re", "ℑ": r"\Im", "ℵ": r"\aleph",
    "°": r"^\circ", "‰": r"\permil",
    "∴": r"\therefore", "∵": r"\because",
}

_NARY_MAP: dict[str, str] = {
    "∑": r"\sum", "∏": r"\prod", "∐": r"\coprod",
    "∫": r"\int", "∬": r"\iint", "∭": r"\iiint", "∮": r"\oint",
    "⋃": r"\bigcup", "⋂": r"\bigcap", "⋁": r"\bigvee", "⋀": r"\bigwedge",
    "⨁": r"\bigoplus", "⨂": r"\bigotimes",
}

_ACCENT_MAP: dict[str, str] = {
    "\u0302": r"\hat", "^": r"\hat", "ˆ": r"\hat",
    "\u0304": r"\bar", "¯": r"\bar", "‾": r"\bar", "―": r"\bar",
    "\u0303": r"\tilde", "~": r"\tilde", "˜": r"\tilde",
    "\u20d7": r"\vec", "→": r"\vec", "⃗": r"\vec",
    "\u0307": r"\dot", "˙": r"\dot",
    "\u0308": r"\ddot", "¨": r"\ddot",
    "\u0301": r"\acute", "´": r"\acute",
    "\u0300": r"\grave", "`": r"\grave",
    "\u0306": r"\breve", "˘": r"\breve",
    "\u030c": r"\check", "ˇ": r"\check",
}

_STANDARD_FUNCS = {
    "sin", "cos", "tan", "cot", "sec", "csc",
    "arcsin", "arccos", "arctan", "sinh", "cosh", "tanh", "coth",
    "log", "ln", "lg", "exp", "lim", "limsup", "liminf",
    "max", "min", "sup", "inf", "arg", "det", "dim", "ker", "deg",
    "gcd", "lcm", "mod", "Pr", "Tr", "rank",
}


def _local(tag: str) -> str:
    """Return XML local tag name without namespace prefix."""
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _attr(elem: ET.Element | None, name: str, default: str = "") -> str:
    if elem is None:
        return default
    for key in (f"{{{_MATH_NS}}}{name}", f"{{{_WORD_NS}}}{name}", name):
        if key in elem.attrib:
            return elem.attrib[key]
    return default


def _child(elem: ET.Element, name: str) -> ET.Element | None:
    for node in elem:
        if _local(node.tag) == name:
            return node
    return None


def _children(elem: ET.Element, name: str) -> list[ET.Element]:
    return [node for node in elem if _local(node.tag) == name]


def _append_token(parts: list[str], token: str) -> None:
    if not token:
        return
    if parts:
        prev = parts[-1]
        if prev.endswith("\\") is False and re.search(r"\\[A-Za-z]+$", prev) and token[0].isascii() and token[0].isalpha():
            parts.append(" ")
    parts.append(token)


def _convert_text(text: str) -> str:
    parts: list[str] = []
    for ch in text:
        mapped = _UNICODE_LATEX.get(ch)
        if mapped is not None:
            _append_token(parts, mapped)
        else:
            _append_token(parts, ch)
    return "".join(parts)


def _escape_delim(char: str) -> str:
    if not char:
        return "."
    if char in ("{", "}"):
        return "\\" + char
    if char == "‖":
        return r"\|"
    if char in ("⟨", "⟩", "⌈", "⌉", "⌊", "⌋"):
        return _UNICODE_LATEX[char]
    return char


def _wrap_group(latex: str) -> str:
    return latex if len(latex) == 1 and latex.isalnum() else f"{{{latex}}}"


def omml_to_latex(elem: ET.Element) -> str:
    """Recursively convert an OMML XML element into a LaTeX expression string."""
    tag = _local(elem.tag)

    if tag in ("oMath", "oMathPara", "e", "num", "den", "sub", "sup", "deg",
               "lim", "fName", "box", "borderBox", "groupChr", "phant", "oMathParaPr"):
        if tag == "oMathParaPr":
            return ""
        parts: list[str] = []
        for node in elem:
            _append_token(parts, omml_to_latex(node))
        return "".join(parts).strip()

    if tag in ("rPr", "fPr", "radPr", "sSupPr", "sSubPr", "sSubSupPr", "sPrePr",
               "naryPr", "dPr", "mPr", "eqArrPr", "accPr", "barPr", "limLowPr",
               "limUppPr", "funcPr", "boxPr", "borderBoxPr", "groupChrPr",
               "phantPr", "ctrlPr", "pPr"):
        return ""

    if tag == "r":
        parts = []
        for node in elem:
            if _local(node.tag) == "t" and node.text:
                _append_token(parts, _convert_text(node.text))
            elif _local(node.tag) not in ("rPr",):
                _append_token(parts, omml_to_latex(node))
        return "".join(parts)

    if tag == "t":
        return _convert_text(elem.text or "")

    if tag == "f":
        fpr = _child(elem, "fPr")
        ftype = _attr(_child(fpr, "type"), "val") if fpr is not None else ""
        num = omml_to_latex(_child(elem, "num")) if _child(elem, "num") is not None else ""
        den = omml_to_latex(_child(elem, "den")) if _child(elem, "den") is not None else ""
        if ftype == "lin":
            return f"{num} / {den}"
        if ftype == "noBar":
            return rf"\genfrac{{}}{{}}{{0pt}}{{}}{{{num}}}{{{den}}}"
        return rf"\frac{{{num}}}{{{den}}}"

    if tag == "rad":
        rad_pr = _child(elem, "radPr")
        deg_hide = _attr(_child(rad_pr, "degHide"), "val") if rad_pr is not None else ""
        deg_el = _child(elem, "deg")
        deg = omml_to_latex(deg_el).strip() if deg_el is not None else ""
        base_el = _child(elem, "e")
        base = omml_to_latex(base_el) if base_el is not None else ""
        if deg and deg_hide not in ("1", "true", "on"):
            return rf"\sqrt[{deg}]{{{base}}}"
        return rf"\sqrt{{{base}}}"

    if tag == "sSup":
        base = omml_to_latex(_child(elem, "e")) if _child(elem, "e") is not None else ""
        sup = omml_to_latex(_child(elem, "sup")) if _child(elem, "sup") is not None else ""
        return f"{base}^{{{sup}}}"

    if tag == "sSub":
        base = omml_to_latex(_child(elem, "e")) if _child(elem, "e") is not None else ""
        sub = omml_to_latex(_child(elem, "sub")) if _child(elem, "sub") is not None else ""
        return f"{base}_{{{sub}}}"

    if tag == "sSubSup":
        base = omml_to_latex(_child(elem, "e")) if _child(elem, "e") is not None else ""
        sub = omml_to_latex(_child(elem, "sub")) if _child(elem, "sub") is not None else ""
        sup = omml_to_latex(_child(elem, "sup")) if _child(elem, "sup") is not None else ""
        return f"{base}_{{{sub}}}^{{{sup}}}"

    if tag == "sPre":
        sub = omml_to_latex(_child(elem, "sub")) if _child(elem, "sub") is not None else ""
        sup = omml_to_latex(_child(elem, "sup")) if _child(elem, "sup") is not None else ""
        base = omml_to_latex(_child(elem, "e")) if _child(elem, "e") is not None else ""
        pre = ""
        if sub:
            pre += f"_{{{sub}}}"
        if sup:
            pre += f"^{{{sup}}}"
        return f"{{}}{pre}{base}"

    if tag == "nary":
        nary_pr = _child(elem, "naryPr")
        chr_val = _attr(_child(nary_pr, "chr"), "val", "∫") if nary_pr is not None else "∫"
        op = _NARY_MAP.get(chr_val, _UNICODE_LATEX.get(chr_val, chr_val))
        sub_el = _child(elem, "sub")
        sup_el = _child(elem, "sup")
        base_el = _child(elem, "e")
        sub = omml_to_latex(sub_el).strip() if sub_el is not None else ""
        sup = omml_to_latex(sup_el).strip() if sup_el is not None else ""
        base = omml_to_latex(base_el).strip() if base_el is not None else ""
        out = op
        if sub:
            out += f"_{{{sub}}}"
        if sup:
            out += f"^{{{sup}}}"
        if base:
            out += f" {base}"
        return out

    if tag == "d":
        dpr = _child(elem, "dPr")
        beg_el = _child(dpr, "begChr") if dpr is not None else None
        end_el = _child(dpr, "endChr") if dpr is not None else None
        sep_el = _child(dpr, "sepChr") if dpr is not None else None
        beg = beg_el.attrib.get(f"{{{_MATH_NS}}}val", beg_el.attrib.get("val", "(")) if beg_el is not None else "("
        end = end_el.attrib.get(f"{{{_MATH_NS}}}val", end_el.attrib.get("val", ")")) if end_el is not None else ")"
        sep = sep_el.attrib.get(f"{{{_MATH_NS}}}val", sep_el.attrib.get("val", ",")) if sep_el is not None else ","
        items = [omml_to_latex(child) for child in _children(elem, "e")]
        inner = f" {sep} ".join(items) if sep.strip() else " ".join(items)
        return rf"\left{_escape_delim(beg)}{inner}\right{_escape_delim(end)}"

    if tag == "m":
        rows: list[str] = []
        for mr in _children(elem, "mr"):
            cells = [omml_to_latex(cell) for cell in _children(mr, "e")]
            rows.append(" & ".join(cells))
        return r"\begin{matrix} " + r" \\ ".join(rows) + r" \end{matrix}"

    if tag == "eqArr":
        lines = [omml_to_latex(child) for child in _children(elem, "e")]
        return r"\begin{aligned} " + r" \\ ".join(lines) + r" \end{aligned}"

    if tag == "acc":
        acc_pr = _child(elem, "accPr")
        chr_val = _attr(_child(acc_pr, "chr"), "val", "\u0302") if acc_pr is not None else "\u0302"
        cmd = _ACCENT_MAP.get(chr_val, r"\hat")
        base = omml_to_latex(_child(elem, "e")) if _child(elem, "e") is not None else ""
        return f"{cmd}{{{base}}}"

    if tag == "bar":
        bar_pr = _child(elem, "barPr")
        pos = _attr(_child(bar_pr, "pos"), "val", "top") if bar_pr is not None else "top"
        base = omml_to_latex(_child(elem, "e")) if _child(elem, "e") is not None else ""
        cmd = r"\underline" if pos == "bot" else r"\overline"
        return f"{cmd}{{{base}}}"

    if tag == "limLow":
        base = omml_to_latex(_child(elem, "e")) if _child(elem, "e") is not None else ""
        lim = omml_to_latex(_child(elem, "lim")) if _child(elem, "lim") is not None else ""
        return rf"\underset{{{lim}}}{{{base}}}"

    if tag == "limUpp":
        base = omml_to_latex(_child(elem, "e")) if _child(elem, "e") is not None else ""
        lim = omml_to_latex(_child(elem, "lim")) if _child(elem, "lim") is not None else ""
        return rf"\overset{{{lim}}}{{{base}}}"

    if tag == "func":
        fname_el = _child(elem, "fName")
        fname = omml_to_latex(fname_el).strip() if fname_el is not None else ""
        base_el = _child(elem, "e")
        base = omml_to_latex(base_el).strip() if base_el is not None else ""
        if fname in _STANDARD_FUNCS:
            return rf"\{fname} {base}".strip()
        if fname.startswith("\\"):
            return f"{fname} {base}".strip()
        return rf"\operatorname{{{fname}}} {base}".strip() if fname else base

    parts = []
    for node in elem:
        _append_token(parts, omml_to_latex(node))
    return "".join(parts)


def docx_has_omml(path: Path) -> bool:
    """Return True if a ``.docx`` archive contains Office Math (``oMath``) XML."""
    try:
        with zipfile.ZipFile(path, "r") as archive:
            if _DOCUMENT_XML not in archive.namelist():
                return False
            data = archive.read(_DOCUMENT_XML)
            return b"oMath" in data
    except (OSError, zipfile.BadZipFile, KeyError):
        return False


def _register_namespaces(xml_bytes: bytes) -> None:
    """Register original and standard OOXML prefixes so serialized XML stays clean."""
    for prefix, uri in _OOXML_NAMESPACES.items():
        ET.register_namespace(prefix, uri)
    try:
        for _event, (prefix, uri) in ET.iterparse(BytesIO(xml_bytes), events=("start-ns",)):
            if prefix and not prefix.startswith("ns"):
                ET.register_namespace(prefix, uri)
    except ET.ParseError:
        pass


def _make_placeholder_run(token: str) -> ET.Element:
    run = ET.Element(f"{{{_WORD_NS}}}r")
    text = ET.SubElement(run, f"{{{_WORD_NS}}}t")
    text.text = token
    return run


def _replace_omml_nodes(parent: ET.Element, placeholders: dict[str, str]) -> None:
    """Recursively replace ``m:oMathPara`` and standalone ``m:oMath`` nodes in place."""
    children = list(parent)
    for idx, child in enumerate(children):
        tag = _local(child.tag)
        if tag == "oMathPara":
            math_nodes = _children(child, "oMath")
            if math_nodes:
                latex = "\n".join(
                    filter(None, (omml_to_latex(m).strip() for m in math_nodes))
                )
            else:
                latex = omml_to_latex(child).strip()
            if latex:
                token = f"{_PLACEHOLDER_PREFIX}{len(placeholders)}{_PLACEHOLDER_SUFFIX}"
                placeholders[token] = f"\n\n$$\n{latex}\n$$\n\n"
                parent[idx] = _make_placeholder_run(token)
            else:
                parent[idx] = _make_placeholder_run("")
        elif tag == "oMath":
            latex = omml_to_latex(child).strip()
            if latex:
                token = f"{_PLACEHOLDER_PREFIX}{len(placeholders)}{_PLACEHOLDER_SUFFIX}"
                placeholders[token] = f"${latex}$"
                parent[idx] = _make_placeholder_run(token)
            else:
                parent[idx] = _make_placeholder_run("")
        else:
            _replace_omml_nodes(child, placeholders)


def inject_docx_math_placeholders(path: Path) -> tuple[bytes, dict[str, str]] | None:
    """Replace OMML equations in ``word/document.xml`` with plain placeholders.

    Returns ``(modified_docx_bytes, placeholders)`` so the entire document can
    still be converted through the single ``MarkItDown`` pipeline, or ``None``
    when the ``.docx`` contains no OMML equations.
    """
    if not docx_has_omml(path):
        return None
    with zipfile.ZipFile(path, "r") as src:
        xml_bytes = src.read(_DOCUMENT_XML)
        _register_namespaces(xml_bytes)
        root = ET.fromstring(xml_bytes)
        placeholders: dict[str, str] = {}
        _replace_omml_nodes(root, placeholders)
        if not placeholders:
            return None
        new_xml = ET.tostring(root, encoding="utf-8", xml_declaration=True)

        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as dst:
            for item in src.infolist():
                payload = new_xml if item.filename == _DOCUMENT_XML else src.read(item.filename)
                dst.writestr(item, payload)
        return buf.getvalue(), placeholders


def restore_math_placeholders(markdown: str, placeholders: dict[str, str]) -> str:
    """Restore raw LaTeX expressions after ``MarkItDown`` converts the document."""
    if not placeholders:
        return markdown
    out = markdown
    for token, latex in placeholders.items():
        out = out.replace(token, latex)
    return out
