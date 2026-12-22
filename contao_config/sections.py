"""
Field-by-field comparison of Contao edit forms (old vs new) - pure logic, no browser.

For two matching records every control is classified:
  same        identical on both portals
  auto        exists on both forms (same name), value differs and is safe to copy -> applied automatically
  ask         same name but sensitive (alias, language, jump-to page, templates...) or a renamed field found by its label
              -> only after the operator approves
  new_fields  exists only on the NEW form and has no old equivalent -> the operator may supply a value
  protected   access / publication / structure / environment fields (never copied)
  unsafe      differs but cannot be copied reliably (unmapped page reference, option missing in the new form...)
Select values are compared by their visible LABEL (option ids differ between installations) and page references are mapped
from old to new ids by page title; a reference that does not map to exactly one new page is never copied.
"""

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from contao_config.manifest import FORBIDDEN_FIELDS

PAGE_REF = {"pages", "jumpTo", "rootPage"}
APPROVAL_NAMES = {"alias", "language", "jumpTo", "redirect", "url", "fallback", "rootPage"}
APPROVAL_RE = re.compile(r"(tpl|template)$", re.IGNORECASE)
INTERNAL_RE = re.compile(r"^(REQUEST_TOKEN|FORM_.*|save.*)$")
PLAIN = {"text", "textarea", "number", "email", "url", "search", "tel"}
WRITABLE_NEW = PLAIN | {"select", "checkbox"}


@dataclass(frozen=True)
class Section:
    id: str
    sop: str
    label: str
    do: str
    table: Optional[str]      # table of the edit form
    themed: bool = False      # records are listed per theme (modules, layouts)


SECTIONS: Dict[str, Section] = {s.id: s for s in (
    Section("pages", "4", "Pages", "page", None),
    Section("articles", "6", "Articles", "article", "tl_article"),
    Section("news-archives", "7", "News archives", "news", "tl_news_archive"),
    Section("modules", "5", "Frontend modules", "themes", "tl_module", themed=True),
    Section("layouts", "10", "Page layouts", "themes", "tl_layout", themed=True),
)}
DEFAULT_SECTIONS = ["pages", "modules", "articles", "layouts"]


def clean_label(label: str) -> str:
    """Drops the trailing [alias] / (type) Contao appends to list rows."""
    return re.sub(r"\s*[\[(][^\])]*[\])]\s*$", "", (label or "").strip()).strip()


def label_key(label: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", clean_label(label).lower())


def norm_value(v: Any) -> str:
    return ("" if v is None else str(v)).replace("\r\n", "\n").strip()


def _plain_key(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def _ids(v: Any) -> List[str]:
    return [p.strip() for p in norm_value(v).split(",") if p.strip()]


def selected_label(f: Dict[str, Any]) -> str:
    for o in f.get("options", []):
        if o["value"] == f.get("value"):
            return o["label"]
    return ""


def shown(f: Dict[str, Any]) -> str:
    """Human readable current value of a field."""
    if f.get("type") == "select":
        return selected_label(f) or norm_value(f.get("value"))
    if f.get("type") == "checkbox":
        return "on" if norm_value(f.get("value")) else "off"
    return norm_value(f.get("value"))


def match_records(old: List[Dict[str, Any]], new: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Pairs records by cleaned label. A label that is not unique on both sides is never paired (reported as ambiguous)."""
    def groups(recs):
        out: Dict[str, List[Dict[str, Any]]] = {}
        for r in recs:
            out.setdefault(label_key(r["label"]), []).append(r)
        return out

    og, ng = groups(old), groups(new)
    pairs, missing, ambiguous = [], [], []
    for k, olist in og.items():
        if not k:
            continue
        nlist = ng.get(k, [])
        if not nlist:
            missing += [clean_label(r["label"]) for r in olist]
        elif len(olist) == 1 and len(nlist) == 1:
            pairs.append((olist[0], nlist[0]))
        else:
            ambiguous.append(clean_label(olist[0]["label"]))
    extra = [clean_label(r["label"]) for k, rl in ng.items() if k and k not in og for r in rl]
    return {"pairs": pairs, "missing_in_new": sorted(missing), "ambiguous": sorted(set(ambiguous)), "extra_in_new": sorted(extra)}


def desired_for(name: str, o: Dict[str, Any], n: Dict[str, Any], ctx: Dict[str, Any]) -> Tuple[str, Optional[str], Optional[str], str]:
    """-> (status, desired value, widget, reason); status is 'same', 'set' or 'unsafe'."""
    ot, nt = o["type"], n["type"]
    if n.get("readonly"):
        return "unsafe", None, None, "read-only on the new portal"
    if "multi" in (ot, nt) or "select-multiple" in (ot, nt):
        return "unsafe", None, None, "multi-value widget is not copied"
    if ot == "hidden" or nt == "hidden":
        if ot != nt:
            return "unsafe", None, None, "widget differs between the portals"
        if name in PAGE_REF:
            old_ids = _ids(o["value"])
            old_titles = ctx.get("old_titles", {})
            by_key = ctx.get("new_by_key", {})
            mapped, bad = [], []
            for i in old_ids:
                title = old_titles.get(i)
                cands = by_key.get(label_key(title), []) if title else []
                if len(cands) == 1:
                    mapped.append(cands[0])
                else:
                    bad.append(title or f"id {i}")
            if bad:
                return "unsafe", None, None, "page not found exactly once in the new portal: " + ", ".join(bad)
            if _ids(n["value"]) == mapped:
                return "same", None, None, ""
            return "set", ",".join(mapped), "hidden", ""
        return "unsafe", None, None, "reference widget (file / article picker) is not mapped"
    if ot != nt and not (ot in PLAIN and nt in PLAIN):
        return "unsafe", None, None, f"widget type differs ({ot} vs {nt})"
    if nt == "select":
        ov, nv = norm_value(o["value"]), norm_value(n["value"])
        ol, nl = selected_label(o), selected_label(n)
        if not ol:
            if ov:
                return "unsafe", None, None, "old value is not among its own options"
            if not nv:
                return "same", None, None, ""
            return ("set", "", None, "") if any(opt["value"] == "" for opt in n["options"]) else \
                ("unsafe", None, None, "old value is empty and the new form has no blank option")
        if _plain_key(ol) == _plain_key(nl):
            return "same", None, None, ""
        cands = [opt for opt in n["options"] if _plain_key(opt["label"]) == _plain_key(ol)]
        if len(cands) == 1:
            return "set", cands[0]["value"], None, ""
        return "unsafe", None, None, f"option '{ol}' is not available (or ambiguous) in the new form"
    if nt == "checkbox":
        ob, nb = bool(norm_value(o["value"])), bool(norm_value(n["value"]))
        return ("same", None, None, "") if ob == nb else ("set", "1" if ob else "", None, "")
    if nt in PLAIN:
        ov, nv = norm_value(o["value"]), norm_value(n["value"])
        return ("same", None, None, "") if ov == nv else ("set", ov, None, "")
    return "unsafe", None, None, f"widget type '{nt}' is not copied"


def _is_sensitive(name: str) -> bool:
    return name in APPROVAL_NAMES or bool(APPROVAL_RE.search(name))


def _plan(name: str, n: Dict[str, Any], o: Optional[Dict[str, Any]], desired: str, widget: Optional[str], **extra) -> Dict[str, Any]:
    plan = {"name": name, "label": n.get("label") or name, "type": n["type"], "legend": n.get("legend", ""),
            "before": norm_value(n.get("value")), "desired": desired, "widget": widget,
            "old": shown(o) if o else "", "new": shown(n)}
    if n["type"] == "select":
        by_value = {opt["value"]: opt["label"] for opt in n["options"]}
        plan["desired_label"] = by_value.get(desired, desired)
    plan.update(extra)
    return plan


def diff_forms(old: Dict[str, Any], new: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    of, nf = old["fields"], new["fields"]
    out: Dict[str, Any] = {"auto": [], "ask": [], "new_fields": [], "protected": [], "unsafe": [], "same": 0,
                           "old_only": [], "legends_missing": [], "buttons_missing": []}

    for name, n in nf.items():
        o = of.get(name)
        if o is None or INTERNAL_RE.match(name) or name == "orderPages":
            continue
        status, desired, widget, reason = desired_for(name, o, n, ctx)
        if status == "same":
            out["same"] += 1
            continue
        item = {"name": name, "label": n.get("label") or name, "old": shown(o), "new": shown(n)}
        if name in FORBIDDEN_FIELDS:
            out["protected"].append(item)
        elif status == "unsafe":
            out["unsafe"].append({**item, "reason": reason})
        else:
            out["ask" if _is_sensitive(name) else "auto"].append(_plan(name, n, o, desired, widget))

    pages = next((p for p in out["auto"] + out["ask"] if p["name"] == "pages"), None)
    nop = nf.get("orderPages")
    if pages and nop and nop["type"] == "hidden" and norm_value(nop["value"]) != pages["desired"]:
        out["ask" if _is_sensitive("pages") else "auto"].append(_plan("orderPages", nop, of.get("orderPages"), pages["desired"], "hidden"))

    old_only = {k: v for k, v in of.items() if k not in nf and not INTERNAL_RE.match(k) and k != "orderPages"}
    by_label: Dict[str, List[str]] = {}
    for k, v in old_only.items():
        if _plain_key(v.get("label")):
            by_label.setdefault(_plain_key(v["label"]), []).append(k)
    renamed_from = set()
    for name, n in nf.items():
        if name in of or INTERNAL_RE.match(name) or name in FORBIDDEN_FIELDS or name == "orderPages":
            continue
        if n["type"] not in WRITABLE_NEW or n.get("readonly"):
            continue
        cands = by_label.get(_plain_key(n.get("label")), []) if _plain_key(n.get("label")) else []
        if len(cands) == 1 and old_only[cands[0]]["type"] in WRITABLE_NEW:
            renamed_from.add(cands[0])
            status, desired, widget, reason = desired_for(name, old_only[cands[0]], n, ctx)
            if status == "same":
                out["same"] += 1
            elif status == "set":
                out["ask"].append(_plan(name, n, old_only[cands[0]], desired, widget, origin="renamed", old_name=cands[0]))
            else:
                out["unsafe"].append({"name": name, "label": n.get("label") or name, "old": shown(old_only[cands[0]]), "new": shown(n), "reason": reason})
            continue
        if norm_value(n.get("value")):
            continue   # already has a value (set by an operator or by the new Contao's default): nothing to ask
        out["new_fields"].append({"name": name, "label": n.get("label") or name, "type": n["type"], "legend": n.get("legend", ""),
                                  "options": n.get("options", []), "current": shown(n), "before": norm_value(n.get("value"))})
    out["old_only"] = [{"name": k, "label": v.get("label") or k} for k, v in old_only.items() if k not in renamed_from]

    new_legends = {_plain_key(x) for x in new.get("legends", [])}
    out["legends_missing"] = [x for x in old.get("legends", []) if _plain_key(x) not in new_legends]
    new_buttons = {_plain_key(x) for x in new.get("buttons", [])}
    out["buttons_missing"] = [x for x in old.get("buttons", []) if _plain_key(x) not in new_buttons]
    return out
