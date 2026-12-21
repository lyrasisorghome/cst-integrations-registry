import json
from pathlib import Path

import pytest
import yaml

import pr_comment
from build_site import Markdown, build_site, format_date
from build_index import build_index
from issue_to_record import (
    build_record,
    find_problems,
    is_submission,
    issue_comment,
    load_form,
    parse_answers,
    split_choices,
    to_yaml,
)
from registry_lib import (
    FORM_FIELDS,
    FORM_ONLY_FIELDS,
    ISSUE_TEMPLATE_DIR,
    SCHEMA_PATH,
    SYSTEM_FIELDS,
    VOCAB_PATH,
    RegistryError,
    load_config,
    load_vocabularies,
    load_yaml,
)
from sync_vocabularies import issue_forms, render, synced_form, synced_schema
from validate_registry import Problem, duplicate_advisories, load_records, title_similarity, write_report

GOOD = """\
id: {id}
title: {title}
source_system: [ArchivesSpace]
target_system: [DSpace]
integration_type: Linking
protocol: [REST API]
status: {status}
description: Bidirectional URI linking between AS digital objects and DSpace items.
submitted_by: {submitted_by}
submitted_date: {submitted_date}
"""

ID_A = "550e8400-e29b-41d4-a716-446655440000"
ID_B = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


def write_record(directory, record_id=ID_A, **fields):
    values = {"id": record_id, "title": "ArchivesSpace to DSpace linking", "status": "Active",
              "submitted_by": "Example University", "submitted_date": "2026-05-15T14:30:00Z", **fields}
    path = directory / f"{record_id}.yaml"
    path.write_text(GOOD.format(**values), encoding="utf-8")
    return path


def messages(problems, level="error"):
    return [p.message for p in problems if p.level == level]


def test_schema_is_in_sync_with_vocabularies():
    current = SCHEMA_PATH.read_text(encoding="utf-8")
    assert render(synced_schema(json.loads(current), load_vocabularies())) == current


def test_repository_config_and_vocabularies_load():
    load_config()
    load_vocabularies()


def test_unquoted_timestamps_stay_strings(tmp_path):
    path = tmp_path / "r.yaml"
    path.write_text("submitted_date: 2026-05-15T14:30:00Z\nlast_verified_date: 2026-04-01\n")
    assert load_yaml(path) == {"submitted_date": "2026-05-15T14:30:00Z", "last_verified_date": "2026-04-01"}


def test_valid_record_with_unquoted_date_passes(tmp_path):
    write_record(tmp_path)
    records, problems = load_records(tmp_path)
    assert list(records) == [ID_A]
    assert problems == []


def test_schema_errors_name_the_field(tmp_path):
    write_record(tmp_path, status="Archived")
    _, problems = load_records(tmp_path)
    assert any(m.startswith("status: 'Archived' is not one of") for m in messages(problems))


def test_id_must_match_filename(tmp_path):
    write_record(tmp_path).rename(tmp_path / f"{ID_B}.yaml")
    _, problems = load_records(tmp_path)
    assert any("must match" in m for m in messages(problems))


def test_wrong_extension_and_bad_yaml(tmp_path):
    (tmp_path / f"{ID_A}.yml").write_text("id: x\n")
    (tmp_path / f"{ID_B}.yaml").write_text("title: [unclosed\n")
    _, problems = load_records(tmp_path)
    titles = sorted(p.title for p in problems)
    assert titles == ["Invalid YAML", "Wrong file extension"]


def test_related_ids_must_exist(tmp_path):
    path = write_record(tmp_path)
    path.write_text(path.read_text() + f"related_scenario_ids: [{ID_B}]\n")
    _, problems = load_records(tmp_path)
    assert messages(problems) == [f"related_scenario_ids: no record with id {ID_B}"]


def test_title_similarity():
    assert title_similarity("ArchivesSpace to DSpace", "archivesspace  to dspace") == 1.0
    assert title_similarity("abc", "xyz") == 0.0


def test_hard_duplicate_is_a_warning(tmp_path):
    write_record(tmp_path, ID_A, title="First integration")
    write_record(tmp_path, ID_B, title="Something else entirely")
    records, problems = load_records(tmp_path)
    warnings = duplicate_advisories(records)
    assert problems == []
    assert len(warnings) == 1 and warnings[0].level == "warning"
    assert "Same submitter" in warnings[0].message


def test_similar_title_is_a_warning_only_for_active_records(tmp_path):
    write_record(tmp_path, ID_A, submitted_by="Library A")
    write_record(tmp_path, ID_B, submitted_by="Library B", title="ArchivesSpace to DSpace linkin")
    records, _ = load_records(tmp_path)
    assert "similar" in duplicate_advisories(records)[0].message

    write_record(tmp_path, ID_A, submitted_by="Library A", status="Retired")
    records, _ = load_records(tmp_path)
    assert duplicate_advisories(records, focus=[ID_B]) == []


def test_focus_limits_duplicate_checks(tmp_path):
    write_record(tmp_path, ID_A)
    write_record(tmp_path, ID_B)
    records, _ = load_records(tmp_path)
    assert duplicate_advisories(records, focus=[]) == []
    assert len(duplicate_advisories(records, focus=[ID_B])) == 1


def test_index_excludes_retired_and_adds_system_fields(tmp_path):
    write_record(tmp_path, ID_A, submitted_date="2026-01-01T00:00:00Z")
    write_record(tmp_path, ID_B, status="Retired")
    records, _ = load_records(tmp_path)
    config = {"base_url": "https://registry.example.org", "exclude_flagged_from_index": False}
    index = build_index(records, load_vocabularies(), config)
    assert index["meta"]["total"] == 1
    entry = index["data"][0]
    assert entry["record_url"] == f"https://registry.example.org/scenarios/{ID_A}/"
    assert entry["flagged"] is False
    assert entry["updated_date"] == "2026-01-01T00:00:00Z"


def test_bad_config_is_rejected(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("base_url: https://example.org/\nrepository_url: https://github.com/x/y\n"
                    "duplicate_title_similarity: 2\nexclude_flagged_from_index: no\n")
    with pytest.raises(RegistryError) as e:
        load_config(path)
    assert str(e.value).count("\n") == 1  # base_url and similarity; "no" is a YAML boolean


def test_config_overrides():
    config = load_config(overrides={"base_url": "https://example.github.io/registry", "repository_url": None})
    assert config["base_url"] == "https://example.github.io/registry"
    assert config["repository_url"] == load_config()["repository_url"]
    with pytest.raises(RegistryError, match="base_url"):
        load_config(overrides={"base_url": ""})


FORM = """\
name: Submit an integration
body:
  # Systems
  - type: dropdown
    id: source_system
    attributes:
      label: Source system(s)
      multiple: true
      options:
        - ArchivesSpace
  - type: dropdown
    id: hosting
    attributes:
      label: Hosting
      options:
        - Hosted
        - Self-hosted
"""


def test_form_dropdowns_sync_and_keep_the_rest():
    vocab = load_vocabularies()
    synced = synced_form(FORM, vocab)
    form = yaml.safe_load(synced)
    assert form["body"][0]["attributes"]["options"] == vocab["systems_values"]
    assert form["body"][1]["attributes"]["options"] == ["Hosted", "Self-hosted"]
    assert "# Systems" in synced
    assert synced_form(synced, vocab) == synced


def test_issue_forms_skip_chooser_config(tmp_path):
    for name in ("config.yml", "submit.yml", "README.md"):
        (tmp_path / name).write_text("")
    assert [p.name for p in issue_forms(tmp_path)] == ["submit.yml"]
    assert issue_forms(tmp_path / "missing") == []


def test_report_round_trips_into_a_comment(tmp_path):
    problems = [Problem("error", tmp_path / "a.yaml", "Schema error", "status: bad"),
                Problem("warning", tmp_path / "b.yaml", "Possible duplicate", "Title is 90% similar")]
    write_report(tmp_path / "report.json", problems, 2)
    report = json.loads((tmp_path / "report.json").read_text())
    body = pr_comment.render(report, "https://example.org/run")
    assert body.startswith(pr_comment.MARKER)
    assert "**1 error**" in body and "**1 warning**" in body
    assert "Checked 2 records. [View the validation run](https://example.org/run)" in body


def test_comment_neutralizes_untrusted_text():
    report = {"record_count": 1, "problems": [
        {"level": "warning", "path": "x`y.yaml", "title": "Possible duplicate",
         "message": 'Similar to "[click](https://evil.example) @lyrasisorghome/registry-admins #1 <img>"'}]}
    body = pr_comment.render(report)
    assert "[click](" not in body and "<img>" not in body
    assert "@lyrasisorghome" not in body and "#1" not in body
    assert "`x'y.yaml`" in body


def test_clean_report_comment():
    assert "✅" in pr_comment.render({"record_count": 0, "problems": []})


def form_fields(path=ISSUE_TEMPLATE_DIR / "submit-integration.yml"):
    """The submission form's fields (everything but markdown blocks), by id."""
    return {item["id"]: item for item in load_yaml(path)["body"] if item["type"] != "markdown"}


def test_form_covers_the_schema():
    """Renaming or adding a schema field fails until the Issue Form matches."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    fields = form_fields()
    assert set(fields) - FORM_ONLY_FIELDS == set(schema["properties"]) - SYSTEM_FIELDS
    for name in set(schema["required"]) - SYSTEM_FIELDS:
        assert fields[name].get("validations", {}).get("required") is True, f"{name} must be required"


def test_form_vocabulary_fields_are_dropdowns():
    fields = form_fields()
    assert {i for i, f in fields.items() if f["type"] == "dropdown"} == set(FORM_FIELDS)
    for name in ("source_system", "target_system", "protocol"):
        assert fields[name]["attributes"].get("multiple") is True


def test_form_leaves_out_admin_only_statuses():
    vocab = load_vocabularies()
    options = form_fields()["status"]["attributes"]["options"]
    assert options == [s for s in vocab["statuses_values"] if s not in vocab["form_exclude_statuses"]]
    assert "Recalled" not in options


def test_form_must_offer_a_status(tmp_path):
    text = VOCAB_PATH.read_text(encoding="utf-8")
    old = "form_exclude_statuses:\n  - Retired\n  - Recalled\n"
    assert old in text
    path = tmp_path / "vocabularies.yaml"
    path.write_text(text.replace(old, "form_exclude_statuses: [Active, Experimental, Deprecated, Retired, Recalled]\n"))
    with pytest.raises(RegistryError, match="at least one status"):
        load_vocabularies(path)


ID_C = "9b2f4c1e-3d5a-4e6f-8a7b-0c1d2e3f4a5b"
SITE_CONFIG = {"base_url": "https://registry.example.org", "repository_url": "https://github.com/example/registry",
               "exclude_flagged_from_index": False}


def build_sample_site(tmp_path, config=SITE_CONFIG):
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    write_record(scenarios, ID_A, title="Active </script><b>linking</b>")
    write_record(scenarios, ID_B, title="Retired deposit", status="Retired", submitted_by="Library B")
    write_record(scenarios, ID_C, title="Recalled spam", status="Recalled", submitted_by="Library C")
    records, problems = load_records(scenarios)
    assert problems == []
    output = tmp_path / "site"
    build_site(records, load_vocabularies(), config, output)
    return output


def test_site_pages_follow_status_rules(tmp_path):
    site = build_sample_site(tmp_path)
    assert (site / "scenarios" / ID_A / "index.html").exists()
    assert (site / "scenarios" / ID_B / "index.html").exists()  # Retired: page kept so links work
    assert not (site / "scenarios" / ID_C).exists()  # Recalled: no page
    search = (site / "index.html").read_text()
    assert ID_A in search and ID_B not in search and "Recalled spam" not in search
    assert "Recalled spam" not in "".join(p.read_text() for p in site.rglob("*.html"))
    assert [r["id"] for r in json.loads((site / "index.json").read_text())["data"]] == [ID_A]
    for name in ("about", "contribute"):
        assert (site / name / "index.html").exists()
    assert 'href="/assets/site.css"' in (site / "404.html").read_text()


def test_site_under_a_subpath(tmp_path):
    site = build_sample_site(tmp_path, SITE_CONFIG | {"base_url": "https://example.github.io/registry"})
    missing = (site / "404.html").read_text()
    assert 'href="/registry/assets/site.css"' in missing and 'href="/registry/about/"' in missing
    assert 'href="/assets/' not in missing


def test_site_escapes_record_text(tmp_path):
    site = build_sample_site(tmp_path)
    search = (site / "index.html").read_text()
    assert "<b>linking</b>" not in search
    data = search.split('id="search-data" type="application/json">')[1].split("</script>")[0]
    assert json.loads(data)[0]["title"] == "Active </script><b>linking</b>"


def test_record_markdown_is_safe():
    md = Markdown(trusted=False, repository_url="https://github.com/example/registry", heading_offset=2)
    html = md("# Heading\n\n<script>x</script>\n\n![pixel](https://evil.example/p.png) [bad](javascript:alert(1)) [ok](https://example.org)")
    assert "<h3>Heading</h3>" in html
    assert "<script>" not in html and "<img" not in html and 'href="javascript' not in html
    assert '<a href="https://example.org" rel="nofollow ugc">ok</a>' in html


def test_doc_markdown_links_point_to_github():
    md = Markdown(trusted=True, repository_url="https://github.com/example/registry")
    html = md("[License](LICENSE) [Site](https://example.org) [Top](#top)\n\n<!-- hidden -->")
    assert 'href="https://github.com/example/registry/blob/main/LICENSE"' in html
    assert 'href="https://example.org"' in html and 'href="#top"' in html
    assert "hidden" in html and "&lt;!--" not in html


def test_format_date():
    assert format_date("2026-05-15T14:30:00Z") == "May 15, 2026"
    assert format_date("2026-04-01") == "April 1, 2026"


# Issue Form submissions

ISSUE_PATH = Path(__file__).parent / "fixtures" / "issue.json"  # a real submission
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def submission(**replacements):
    """The sample issue with some answers changed, given as field id=text."""
    issue, form = json.loads(ISSUE_PATH.read_text(encoding="utf-8")), load_form()
    answers = parse_answers(issue["body"], form) | replacements
    issue["body"] = "\n\n".join(f"### {f['attributes']['label']}\n\n{answers[f['id']]}"
                                for f in form if f["id"] in answers)
    return issue


def convert(**replacements):
    return build_record(submission(**replacements), load_form(), SCHEMA)


def test_form_labels_are_unique():
    labels = [f["attributes"]["label"] for f in load_form()]
    assert len(set(labels)) == len(labels)


def test_submission_becomes_a_valid_record(tmp_path):
    issue = json.loads(ISSUE_PATH.read_text(encoding="utf-8"))
    record = build_record(issue, load_form(), SCHEMA)
    assert record["title"] == "ArchivesSpace full export to GLaDOS"
    assert record["target_system"] == ["Other"]
    assert record["tags"] == ["GLaDOS", "AI", "human", "enrichment"]
    assert record["submitted_date"] == issue["created_at"]
    assert "prerequisites" not in record and "confirmations" not in record
    assert find_problems(record, load_form(), SCHEMA) == []
    (tmp_path / f"{record['id']}.yaml").write_text(to_yaml(record), encoding="utf-8")
    records, problems = load_records(tmp_path)
    assert problems == [] and records[record["id"]][1] == record


def test_record_id_survives_edits_but_differs_between_issues():
    assert convert(title="Something else")["id"] == convert()["id"]
    other = submission() | {"html_url": "https://github.com/x/y/issues/2"}
    assert build_record(other, load_form(), SCHEMA)["id"] != convert()["id"]


def test_submission_answers_are_normalized():
    record = convert(github_id="@someone", min_system_versions="- DSpace 7\n\n* DSpace 7\nVIVO 1",
                     related_scenario_ids=f"https://cstir.lyrasis.org/scenarios/{ID_A.upper()}/",
                     protocol="REST API, SPARQL")
    assert record["github_id"] == "someone"
    assert record["min_system_versions"] == ["DSpace 7", "VIVO 1"]
    assert record["related_scenario_ids"] == [ID_A]
    assert record["protocol"] == ["REST API", "SPARQL"]
    assert convert(github_id="_No response_")["github_id"] == "ryanttb"
    assert split_choices("B, C, A, nope", ["A", "B, C"]) == ["B, C", "A", "nope"]


def test_submission_text_cannot_change_other_fields():
    text = "First line: # not a comment\n### Status\n\nActive\nflagged: true\n---\n### Prerequisites\nnone"
    record = convert(description=text)
    assert record["description"] == text and record["status"] == "Experimental"
    assert yaml.safe_load(to_yaml(record))["description"] == text
    issue = submission(description=text)
    issue["body"] = issue["body"].replace("\n", "\r\n")
    assert build_record(issue, load_form(), SCHEMA)["description"] == text


def test_submission_problems_use_form_labels(tmp_path):
    record = convert(title="Hi", license="do what you like!", documentation_url="example.org",
                     last_verified_date="last week", protocol="Telepathy", description="_No response_",
                     related_scenario_ids=ID_B)
    assert dict(find_problems(record, load_form(), SCHEMA, tmp_path)) == {
        "Integration name": "must be at least 5 characters",
        "Description": "is required",
        "Protocol(s)": '"Telepathy" isn\'t one of the choices',
        "Documentation URL": "must be a full web address starting with http:// or https://",
        "Related registry records": f"there's no record with the ID {ID_B}",
        "Last verified": "must be a date written as YYYY-MM-DD",
        "License": "must be an SPDX license identifier, such as CC-BY-4.0 or MIT",
    }


def test_issues_without_the_form_are_ignored():
    form = load_form()
    for body in (None, "", "The search page is broken.\n\n### Description\n\nIt fails."):
        assert not is_submission(parse_answers(body, form), form)
    assert is_submission(parse_answers(submission()["body"], form), form)


def test_issue_comment():
    assert "ready for review in #7" in issue_comment("sam", [], 7)
    comment = issue_comment("sam", [("Protocol(s)", '"@org/team" isn\'t one of the choices')], 7)
    assert "1 thing needs fixing" in comment and "@org" not in comment
    assert "no longer update it" in issue_comment("sam", [], 7, locked=True)


def test_schema_errors_are_explained_without_patterns(tmp_path):
    path = write_record(tmp_path)
    path.write_text(path.read_text() + "license: do what you like!\ndocumentation_url: example.org\n")
    _, problems = load_records(tmp_path)
    assert messages(problems) == [
        "documentation_url: must be a full web address starting with http:// or https://",
        "license: must be an SPDX license identifier, such as CC-BY-4.0 or MIT",
    ]
