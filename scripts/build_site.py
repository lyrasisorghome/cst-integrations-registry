#!/usr/bin/env python3
"""Build the registry website into _site/ for GitHub Pages.

The site is plain HTML, CSS, and a little JavaScript:

- index.html: search and filter every record in the public index
- scenarios/{id}/index.html: one page per record, at the record's record_url
- about/ and contribute/: README.md and CONTRIBUTING.md
- index.json and schema.json: the public index and record schema, for developers
- 404.html: GitHub Pages serves it for missing pages

Templates are in site/templates/ (Jinja2) and static files in site/static/.
Pages link to each other with relative URLs, so the build can be previewed
locally:

    python scripts/build_site.py && python -m http.server -d _site

The build stops if any record is invalid; run validate_registry.py to see why.
"""

import argparse
import json
import shutil
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

from jinja2 import Environment, FileSystemLoader, StrictUndefined
from markdown_it import MarkdownIt

from build_index import build_index
from registry_lib import ROOT, SCENARIOS_DIR, SCHEMA_PATH, RegistryError, load_config, load_vocabularies
from validate_registry import load_records

SITE_SRC = ROOT / "site"
OUTPUT_DIR = ROOT / "_site"

# Text that searches look through, in addition to the filterable fields.
SEARCH_FIELDS = ("title", "description", "submitted_by", "prerequisites", "configuration_notes",
                 "tags", "min_system_versions", "def_system_versions")


class Markdown:
    """Render Markdown from records (untrusted) or from the repository's own docs (trusted).

    Untrusted Markdown can't include raw HTML or images, its links get
    rel="nofollow ugc", and its headings are moved down so they fit under the
    page's own headings. Relative links in the docs are pointed at the file on
    GitHub.
    """

    def __init__(self, trusted, repository_url, heading_offset=0):
        self.md = MarkdownIt("commonmark", {"html": trusted}).enable(["table", "strikethrough"])
        if not trusted:
            self.md.disable("image")
        self.trusted = trusted
        self.repository_url = repository_url
        self.heading_offset = heading_offset

    def _fix(self, tokens):
        for tok in tokens:
            if tok.type in ("heading_open", "heading_close") and self.heading_offset:
                tok.tag = f"h{min(6, int(tok.tag[1]) + self.heading_offset)}"
            elif tok.type == "link_open":
                href = tok.attrGet("href") or ""
                if self.trusted and not href.startswith(("#", "/", "http://", "https://", "mailto:")):
                    tok.attrSet("href", f"{self.repository_url}/blob/main/{href}")
                if not self.trusted:
                    tok.attrSet("rel", "nofollow ugc")
            if tok.children:
                self._fix(tok.children)

    def __call__(self, text):
        if not text:
            return ""
        tokens = self.md.parse(text)
        self._fix(tokens)
        return self.md.renderer.render(tokens, self.md.options, {})


def format_date(value):
    """'2026-05-15T14:30:00Z' or '2026-05-15' -> 'May 15, 2026'."""
    if not value:
        return ""
    try:
        if "T" in value:
            d = datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        else:
            d = date.fromisoformat(value)
    except ValueError:
        return value
    return f"{d:%B} {d.day}, {d.year}"


def search_entry(record):
    """What search.js needs for one record: its filter values and lowercase search text."""
    parts = [record["id"], record["integration_type"], *record["source_system"], *record["target_system"],
             *record["protocol"]]
    for field in SEARCH_FIELDS:
        value = record.get(field)
        parts.extend(value if isinstance(value, list) else [value] if value else [])
    return {
        "id": record["id"],
        "source_system": record["source_system"],
        "target_system": record["target_system"],
        "integration_type": record["integration_type"],
        "protocol": record["protocol"],
        "status": record["status"],
        "title": record["title"],
        "submitted_date": record["submitted_date"],
        "updated_date": record["updated_date"],
        "text": " ".join(parts).lower(),
    }


def page_records(records, vocab, config):
    """Records that get a page: everything except page_exclude_statuses (and flagged, if configured).

    Every schema field is present in the result (None if the record leaves it
    out), so templates can use optional fields directly while a misspelled
    field name still fails the build.
    """
    fields = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["properties"]
    excluded = set(vocab.get("page_exclude_statuses", []))
    pages = {}
    for record_id, (_, record) in records.items():
        if record["status"] in excluded:
            continue
        if config["exclude_flagged_from_index"] and record.get("flagged"):
            continue
        entry = dict.fromkeys(fields) | record
        entry["record_url"] = f"{config['base_url']}/scenarios/{record_id}/"
        entry["flagged"] = bool(record.get("flagged"))
        entry["updated_date"] = record.get("updated_date") or record["submitted_date"]
        pages[record_id] = entry
    return pages


def build_site(records, vocab, config, output=OUTPUT_DIR):
    output = Path(output)
    if output.exists():
        shutil.rmtree(output)
    output.mkdir(parents=True)
    shutil.copytree(SITE_SRC / "static", output / "assets")

    env = Environment(loader=FileSystemLoader(SITE_SRC / "templates"), autoescape=True,
                      undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    env.filters["date"] = format_date
    record_markdown = Markdown(trusted=False, repository_url=config["repository_url"], heading_offset=2)
    doc_markdown = Markdown(trusted=True, repository_url=config["repository_url"])
    index = build_index(records, vocab, config)
    pages = page_records(records, vocab, config)
    shared = {
        "config": config,
        "issue_form_url": f"{config['repository_url']}/issues/new?template=submit-integration.yml",
    }

    def write(path, template, root, canonical_path, **context):
        target = output / path
        target.parent.mkdir(parents=True, exist_ok=True)
        html = env.get_template(template).render(
            **shared, **context, root=root, canonical_url=f"{config['base_url']}/{canonical_path}")
        target.write_text(html, encoding="utf-8")

    filters = [
        ("source", "source_system", "Source system", vocab["systems_values"]),
        ("target", "target_system", "Target system", vocab["systems_values"]),
        ("type", "integration_type", "Integration type", vocab["integration_types_values"]),
        ("protocol", "protocol", "Protocol", vocab["protocols_values"]),
        ("status", "status", "Status",
         [s for s in vocab["statuses_values"] if s not in vocab.get("index_exclude_statuses", [])]),
    ]
    write("index.html", "search.html", "", "", page="search", records=index["data"], filters=filters,
          search_data=[search_entry(r) for r in index["data"]])

    for record_id, record in pages.items():
        related = [(rid, pages.get(rid)) for rid in record["related_scenario_ids"] or []]
        write(f"scenarios/{record_id}/index.html", "scenario.html", "../../", f"scenarios/{record_id}/",
              page="scenario", record=record, related=related, markdown=record_markdown)

    for name, source, title in (("about", "README.md", "About"), ("contribute", "CONTRIBUTING.md", "Contribute")):
        body = doc_markdown((ROOT / source).read_text(encoding="utf-8"))
        write(f"{name}/index.html", "doc.html", "../", f"{name}/", page=name, title=title, body=body)

    # GitHub Pages serves 404.html at any depth, so its links start from the
    # site's root: "/" on a custom domain, "/{repository}/" on github.io.
    write("404.html", "404.html", f"{urlsplit(config['base_url']).path}/", "404.html", page="404")

    with open(output / "index.json", "w", encoding="utf-8") as f:
        json.dump(index, f, indent=2, ensure_ascii=False)
        f.write("\n")
    shutil.copyfile(SCHEMA_PATH, output / "schema.json")
    return index, pages


def strip_slash(url):
    return url.rstrip("/")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", default=OUTPUT_DIR, type=Path, help=f"where to build the site (default: {OUTPUT_DIR})")
    parser.add_argument("--scenarios", default=SCENARIOS_DIR, type=Path,
                        help="directory of records to build from, e.g. sample records for a preview")
    parser.add_argument("--base-url", type=strip_slash, help="the site's URL, instead of base_url in config.yaml")
    parser.add_argument("--repository-url", type=strip_slash,
                        help="the GitHub repository's URL, instead of repository_url in config.yaml")
    args = parser.parse_args()

    try:
        vocab = load_vocabularies()
        config = load_config(overrides={"base_url": args.base_url, "repository_url": args.repository_url})
    except RegistryError as e:
        print(f"Registry error:\n{e}", file=sys.stderr)
        return 1

    records, problems = load_records(args.scenarios)
    errors = [p for p in problems if p.level == "error"]
    if errors:
        print(f"Not building the site: {len(errors)} invalid record(s). Run scripts/validate_registry.py for details.",
              file=sys.stderr)
        return 1

    index, pages = build_site(records, vocab, config, args.output)
    print(f"Built {args.output}: {index['meta']['total']} record(s) in search, {len(pages)} record page(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
