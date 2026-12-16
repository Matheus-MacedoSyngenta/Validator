"""Prepare selected fields with the record and page context of audited units."""
import json
import re
from collections import defaultdict
from typing import Any

from d2dv.rules.checks import FieldProof
from d2dv.rules.schema import MISSING, Template

Unit = dict[str, Any]


def whole_document(pages: list[str]) -> dict[str, Any]:
    context = "\n\n".join(f"=== PDF PAGE {i} ===\n{text}" for i, text in enumerate(pages, 1))
    return dict(total_pages=len(pages), pages_provided=list(range(1, len(pages) + 1)),
                page_selection="whole document", context_truncated=len(context) > 120000,
                page_context=context[:120000] + ("\n[... truncated ...]" if len(context) > 120000 else ""))


def missing_field(template: Template, path: str, name: str) -> Unit:
    # Schema-only leaves have no row in the audited D2D inventory.
    nodes = [template.root.get("properties", {}).get("response", template.root)]
    for token in re.findall(r"[^.\[\]]+|\[[^\]]*\]", path):
        parts = [part for node in nodes for part in template.parts(node, MISSING)]
        if token.startswith("["):
            nodes = [p["items"] for p in parts if isinstance(p.get("items"), dict)]
        else:
            nodes = [p["properties"][token] for p in parts if token in p.get("properties", {})]
    parts = [p for node in nodes for p in template.parts(node, MISSING)]
    description = next((p["description"] for p in parts if p.get("description")), "")
    allowed = next(([str(v) for v in p["enum"]] for p in parts if "enum" in p), [])
    return dict(field=name, field_path=path, value=None, presence="absent",
                definition=" ".join(description.split())[:700], allowed=allowed)


def selected_units(audited: list[Unit], chosen: dict[str, list[str]], fields: dict[str, FieldProof],
                   pages: list[str], schema: str) -> list[Unit]:
    owners: dict[str, Unit] = {}
    groups: dict[str, list[Unit]] = defaultdict(list)
    found = set()
    targets: dict[str, str] = {}
    id_keys = set()
    for unit in audited:
        owner = unit["owner_path"]
        if owner not in owners:
            owners[owner] = dict(unit)
            owners[owner]["links"] = {}
        if unit["linked_records_json"] != "(none)":
            owners[owner]["links"].update(json.loads(unit["linked_records_json"]))
        for field in unit["inventory"]:
            path = field["field_path"]
            if field.get("own_id") and isinstance(field["value"], str) and field["value"]:
                targets.setdefault(field["value"], unit["record_json"])
                id_keys.add(path.split(".")[-1].lower())
            if chosen.get(path):
                groups[owner].append(field)
                found.add(path)

    whole = None
    template = Template(schema)
    for path, reasons in chosen.items():
        if not reasons or path in found:
            continue
        owner = path.rpartition(".")[0]
        while owner and owner not in owners and "." in owner:
            owner = owner.rpartition(".")[0]
        if owner not in owners:
            owner = path.rpartition(".")[0]
        name = path[len(owner) + 1:] if owner else path
        if fields[path].presence != "absent":
            raise ValueError("A D2D field is missing from the audited inventory")
        groups[owner].append(missing_field(template, path, name))

    result = []
    for owner, inventory in groups.items():
        context = owners.get(owner)
        if context is None:
            context = dict(owner_path=owner, record_family=re.split(r"[.\[]", owner)[0] or "(document level)",
                           record_json="{}", instructions_excerpt=audited[0]["instructions_excerpt"] if audited else
                           (schema[:4000] if schema and not schema.lstrip().startswith("{") else "(none)"))
        if not context.get("pages_provided"):
            if whole is None:
                whole = whole_document(pages)
            context = {**context, **whole}
        for start in range(0, len(inventory), 40):
            name = owner or "(document level)"
            if len(inventory) > 40:
                name += f" (part {start // 40 + 1}/{(len(inventory) + 39) // 40})"
            chunk = inventory[start:start+40]
            links = linked_records(chunk, context.get("links", {}), targets, id_keys)
            result.append({**context, "record_path": name, "inventory": chunk,
                           "linked_records_json": json.dumps(links, indent=2, ensure_ascii=False) if links else "(none)"})
    return result


def linked_records(chunk: list[Unit], audited: dict[str, Any], targets: dict[str, str],
                   id_keys: set[str]) -> dict[str, Any]:
    links = {}
    for field in chunk:
        key = field["field_path"].split(".")[-1].lower()
        if not key.endswith(("_id", "_ids")) or not field["value"]:
            continue
        value = field["value"]
        for item in value if isinstance(value, list) else str(value).split(";"):
            identifier = str(item).strip()
            if identifier in audited:
                links[identifier] = audited[identifier]
            elif identifier in targets:
                # Audited display JSON may be truncated at 20,000 characters.
                try:
                    links[identifier] = json.loads(targets[identifier])
                except ValueError:
                    links[identifier] = targets[identifier]
            elif identifier.lower() in {"not applicable", "not reported", "composite", "n/a", "none"}:
                links[identifier] = "sentinel value: no link"
            elif identifier and key.removesuffix("s") in id_keys:
                links[identifier] = "NOT FOUND in this output"
    return links


def field_text(field: Unit, number: int) -> str:
    value = json.dumps(field["value"], ensure_ascii=False, separators=(",", ":"))
    if field.get("presence") == "absent":
        value = "(absent from extraction)"
    lines = [f"{number}. field: {field['field']}", f"   value: {value}"]
    if field.get("definition"):
        lines.append("   definition: " + field["definition"])
    if allowed := field.get("allowed"):
        suffix = f" (+{len(allowed) - 40} more)" if len(allowed) > 40 else ""
        lines.append("   allowed values: " + " | ".join(allowed[:40]) + suffix)
    return "\n".join(lines)


def messages(system: str, template: str, unit: Unit, inventory: list[Unit]) -> list[dict[str, str]]:
    values = {**unit, "n_fields_for_ai": len(inventory),
              "fields_list_text": "\n".join(field_text(f, n) for n, f in enumerate(inventory, 1)),
              "pages_provided.join(', ')": ", ".join(map(str, unit["pages_provided"]))}
    # Substitute once so expression-like text inside a study remains literal.
    user = re.sub(r"{{ \$json\.(.*?) }}", lambda match: str(values[match[1]]), template.removeprefix("="))
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
