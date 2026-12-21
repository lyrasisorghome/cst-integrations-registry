"""Shared helpers for the registry scripts: paths, YAML loading, vocabularies, and config."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_DIR = ROOT / "registry"
SCENARIOS_DIR = REGISTRY_DIR / "scenarios"
SCHEMA_PATH = REGISTRY_DIR / "schema.json"
VOCAB_PATH = REGISTRY_DIR / "vocabularies.yaml"
CONFIG_PATH = REGISTRY_DIR / "config.yaml"
INDEX_PATH = REGISTRY_DIR / "index.json"
ISSUE_TEMPLATE_DIR = ROOT / ".github" / "ISSUE_TEMPLATE"

# schema.json $defs name -> vocabularies.yaml key
VOCAB_DEFS = {
    "system": "systems",
    "integration_type": "integration_types",
    "protocol": "protocols",
    "status": "statuses",
}

# Issue Form dropdown id -> vocabularies.yaml key
FORM_FIELDS = {
    "source_system": "systems",
    "target_system": "systems",
    "integration_type": "integration_types",
    "protocol": "protocols",
    "status": "statuses",
}

# Record fields the Issue Form doesn't ask for, because automation or
# administrators set them.
SYSTEM_FIELDS = {"id", "submitted_date", "updated_date", "edited_by", "record_url", "flagged"}

# Issue Form fields that aren't record fields.
FORM_ONLY_FIELDS = {"confirmations"}


# Plain-language versions of schema errors that would otherwise quote a regular
# expression or a format name.
FIELD_HINTS = {
    "id": "must be a lowercase UUID",
    "license": "must be an SPDX license identifier, such as CC-BY-4.0 or MIT",
    "github_id": "must be a GitHub username",
    "related_scenario_ids": "must be registry record IDs (lowercase UUIDs)",
}


def format_hint(error):
    """A plain-language message for a pattern or format error from jsonschema, or None."""
    if error.validator not in ("pattern", "format") or not error.absolute_path:
        return None
    field = error.absolute_path[0]
    if field in FIELD_HINTS:
        return FIELD_HINTS[field]
    if error.validator == "format" and error.validator_value == "date":
        return "must be a date written as YYYY-MM-DD"
    if error.validator == "format" and error.validator_value == "date-time":
        return "must be a date and time, such as 2026-05-15T14:30:00Z"
    return "must be a full web address starting with http:// or https://"


class RegistryError(Exception):
    """A problem with the registry's own configuration files."""


class _StringTimestampLoader(yaml.SafeLoader):
    """SafeLoader that leaves timestamps as strings.

    PyYAML turns unquoted values like 2026-05-15T14:30:00Z into datetime
    objects, which then fail the schema's string formats. With this loader a
    record validates the same whether or not its dates are quoted.
    """


_StringTimestampLoader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != "tag:yaml.org,2002:timestamp"]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def load_yaml(path):
    return yaml.load(Path(path).read_text(encoding="utf-8"), Loader=_StringTimestampLoader)


def load_vocabularies(path=VOCAB_PATH):
    """Load vocabularies.yaml and check its structure.

    Returns the parsed file with each list in VOCAB_DEFS also available as
    plain values under "<key>_values". Raises RegistryError listing every
    problem found.
    """
    data = load_yaml(path)
    if not isinstance(data, dict):
        raise RegistryError(f"{Path(path).name}: expected a mapping at the top level")

    errors = []
    for key in VOCAB_DEFS.values():
        entries = data.get(key)
        if not isinstance(entries, list) or not entries:
            errors.append(f"{key}: must be a non-empty list")
            continue

        values = []
        for i, entry in enumerate(entries):
            if key == "systems":
                if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
                    errors.append(f"systems[{i}]: needs a non-empty 'name'")
                    continue
                if "team" in entry and not (isinstance(entry["team"], str) and entry["team"].strip()):
                    errors.append(f"systems[{i}] ({entry['name']}): 'team' must be a non-empty string if present")
                values.append(entry["name"])
            elif isinstance(entry, str) and entry.strip():
                values.append(entry)
            else:
                errors.append(f"{key}[{i}]: must be a non-empty string")

        duplicates = sorted({v for v in values if values.count(v) > 1})
        if duplicates:
            errors.append(f"{key}: duplicate values {duplicates}")
        data[f"{key}_values"] = values

    if not (isinstance(data.get("default_team"), str) and data["default_team"].strip()):
        errors.append("default_team: must be a non-empty string")

    statuses = data.get("statuses_values", [])
    for key in ("index_exclude_statuses", "page_exclude_statuses", "form_exclude_statuses"):
        excluded = data.get(key, [])
        if not isinstance(excluded, list):
            errors.append(f"{key}: must be a list")
            continue
        unknown = [s for s in excluded if s not in statuses]
        if unknown:
            errors.append(f"{key}: not in statuses: {unknown}")
        elif key == "form_exclude_statuses" and statuses and set(statuses) <= set(excluded):
            errors.append(f"{key}: must leave at least one status for the Issue Form")

    if errors:
        raise RegistryError("\n".join(errors))
    return data


def load_config(path=CONFIG_PATH, overrides=None):
    """Load config.yaml and check its values. Raises RegistryError on problems.

    overrides is a dict of settings to use instead of the file's; None values
    are ignored.
    """
    data = load_yaml(path)
    if not isinstance(data, dict):
        raise RegistryError(f"{Path(path).name}: expected a mapping at the top level")
    data |= {key: value for key, value in (overrides or {}).items() if value is not None}

    errors = []
    for key in ("base_url", "repository_url"):
        url = data.get(key)
        if not (isinstance(url, str) and url.startswith(("http://", "https://")) and not url.endswith("/")):
            errors.append(f"{key}: must be an http(s) URL without a trailing slash")
    similarity = data.get("duplicate_title_similarity")
    if isinstance(similarity, bool) or not isinstance(similarity, (int, float)) or not 0 < similarity <= 1:
        errors.append("duplicate_title_similarity: must be a number between 0 and 1")
    if not isinstance(data.get("exclude_flagged_from_index"), bool):
        errors.append("exclude_flagged_from_index: must be true or false")

    if errors:
        raise RegistryError("\n".join(errors))
    return data
