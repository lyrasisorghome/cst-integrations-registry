#!/usr/bin/env python3
"""Turn an Issue Form submission into a scenario record.

Used by the Create record from issue workflow:

    issue_to_record.py convert issue.json --output DIR
        writes registry/scenarios/{id}.yaml, plus the pull request's title and
        body in DIR
    issue_to_record.py comment issue.json --pr 12
        prints the comment for the issue: what to fix, or that it's ready

issue.json is the issue as returned by GitHub's API.

GitHub saves a submission as Markdown, with each field's label as a heading
followed by the answer. Labels are looked up in the form file, so they can be
reworded there without changing this script. How an answer is read depends on
the field's type in the form and in schema.json, so most new fields need no
change here either.

Submissions are untrusted. Their text is only ever written as YAML values, or
escaped in comments.
"""

import argparse
import json
import os
import re
import sys
import uuid
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from pr_comment import escape
from registry_lib import (
    FORM_ONLY_FIELDS,
    ISSUE_TEMPLATE_DIR,
    SCENARIOS_DIR,
    SCHEMA_PATH,
    load_yaml,
)

FORM_PATH = ISSUE_TEMPLATE_DIR / "submit-integration.yml"
COMMENT_MARKER = "<!-- registry-submission -->"
NO_RESPONSE = "_No response_"  # what GitHub writes for a field left blank

_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
_BULLET = re.compile(r"^[-*+]\s+")

# Plain-language versions of errors that would otherwise quote a pattern.
FIELD_HINTS = {
    "license": "must be an SPDX license identifier, such as CC-BY-4.0 or MIT",
    "github_id": "must be a GitHub username",
    "related_scenario_ids": "must be registry record IDs, one per line",
}


def load_form(path=FORM_PATH):
    """The form's fields in order, without its text blocks."""
    return [field for field in load_yaml(path)["body"] if field["type"] != "markdown"]


def parse_answers(body, form):
    """Split an issue body into {field id: answer text}. Fields not found are left out.

    Headings are matched in the form's order, so a heading inside an answer is
    kept as part of the answer unless it's the same as the next field's label.
    """
    lines = (body or "").replace("\r\n", "\n").split("\n")
    found, start = [], 0
    for field in form:
        heading = f"### {field['attributes']['label']}".strip()
        for i in range(start, len(lines)):
            if lines[i].strip() == heading:
                found.append((field["id"], i))
                start = i + 1
                break
    ends = [i for _, i in found[1:]] + [len(lines)]
    return {fid: "\n".join(lines[i + 1:end]).strip() for (fid, i), end in zip(found, ends)}


def is_submission(answers, form):
    """True if at least half the form's fields are there.

    Issues written without the form don't match. A submission opened just
    before a label was reworded still does, and gets an error for that field.
    """
    return len(answers) * 2 >= len(form)


def split_choices(text, options):
    """Split a multi-select answer ("A, B"), allowing for options that contain ", "."""
    choices, rest = [], text
    while rest:
        match = next((o for o in sorted(options, key=len, reverse=True)
                      if rest == o or rest.startswith(o + ", ")), None)
        value = match if match is not None else rest.split(", ", 1)[0]
        choices.append(value)
        rest = rest[len(value) + 2:]
    return choices


def unique(items):
    return list(dict.fromkeys(items))


def build_record(issue, form, schema):
    """The record for a submission, with fields in the schema's order and blank ones left out."""
    answers = parse_answers(issue["body"], form)
    login = issue["user"]["login"]
    # Derived from the issue's URL, so running again for the same issue (after
    # an edit, or to retry) always gives the same id.
    values = {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, issue["html_url"])),
              "submitted_date": issue["created_at"], "github_id": login}

    for field in form:
        fid, text = field["id"], answers.get(field["id"], "")
        if fid in FORM_ONLY_FIELDS or text in ("", NO_RESPONSE):
            continue
        if field["type"] == "dropdown" and field["attributes"].get("multiple"):
            values[fid] = unique(split_choices(text, field["attributes"]["options"]))
        elif schema["properties"][fid].get("type") == "array":
            items = [_BULLET.sub("", line.strip()).strip() for line in text.split("\n")]
            if fid == "related_scenario_ids":  # accept links to records too
                items = [m.group().lower() if (m := _UUID.search(item)) else item for item in items]
            values[fid] = unique(item for item in items if item)
        elif fid == "github_id":
            values[fid] = re.sub(r"^(https?://github\.com/|@)", "", text).rstrip("/")
        else:
            values[fid] = text
    return {name: values[name] for name in schema["properties"] if name in values}


class _RecordDumper(yaml.SafeDumper):
    """Writes multi-line text as | blocks, which are easier to review and edit."""


_RecordDumper.add_representer(str, lambda dumper, value: dumper.represent_scalar(
    "tag:yaml.org,2002:str", value, style="|" if "\n" in value else None))


def to_yaml(record):
    return yaml.dump(record, Dumper=_RecordDumper, sort_keys=False, allow_unicode=True, width=4096)


def _explain(error, field):
    """A schema error in words that make sense to someone filling in the form."""
    if field in FIELD_HINTS and error.validator in ("pattern", "format"):
        return FIELD_HINTS[field]
    if error.validator == "enum":
        return f'"{error.instance}" isn\'t one of the choices'
    if error.validator == "minLength":
        return f"must be at least {error.validator_value} characters"
    if error.validator == "maxLength":
        return f"must be {error.validator_value} characters or fewer"
    if error.validator == "format" and error.validator_value == "date":
        return "must be a date written as YYYY-MM-DD"
    if error.validator in ("pattern", "format"):
        return "must be a full web address starting with http:// or https://"
    return error.message


def find_problems(record, form, schema, scenarios_dir=SCENARIOS_DIR):
    """Everything the submitter needs to fix, as (field label, message) in form order."""
    problems = {}
    for field in schema["required"]:
        if field not in record:
            problems.setdefault(field, []).append("is required")
    validator = Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)
    for error in validator.iter_errors(record):
        if error.absolute_path:
            field = error.absolute_path[0]
            problems.setdefault(field, []).append(_explain(error, field))
    for rid in record.get("related_scenario_ids", []):
        if _UUID.fullmatch(rid) and not (Path(scenarios_dir) / f"{rid}.yaml").exists():
            problems.setdefault("related_scenario_ids", []).append(f"there's no record with the ID {rid}")

    labels = {field["id"]: field["attributes"]["label"] for field in form}
    order = [*labels, *(f for f in problems if f not in labels)]
    return [(labels.get(field, field), message)
            for field in order for message in unique(problems.get(field, []))]


def pr_title(record):
    title = " ".join(record.get("title", "untitled integration").split())
    return f"Add record: {title}"[:250]


def pr_body(issue, record):
    return f"""\
@{issue['user']['login']} submitted this integration through the Issue Form in #{issue['number']}.

Closes #{issue['number']}

## For approvers

- GitHub holds the checks on pull requests made by automation. Select **Approve workflows to run** below to start them; you'll need to do this again after each update. The checks must pass before merging.
- To ask a question, comment here. The submitter is notified.
- To make a small correction, edit `registry/scenarios/{record['id']}.yaml` in this pull request.
- The submitter can make changes by editing the issue, which updates this pull request. That stops once someone edits the files here directly, so their changes aren't overwritten.
- Merging publishes the record and closes the issue. To decline it, close both this pull request and the issue.
"""


def issue_comment(login, problems, pr, locked=False):
    lines = [COMMENT_MARKER]
    if locked:
        lines += [f"Thanks, @{login}. An approver has already edited this record in #{pr}, so changes to this issue "
                  "no longer update it. Please comment on the pull request with anything else you'd like to change."]
    elif problems:
        count = "1 thing needs" if len(problems) == 1 else f"{len(problems)} things need"
        lines += [f"Thanks for your submission, @{login}! It's in #{pr}, but {count} fixing before it can be published:",
                  "", *(f"- **{escape(label)}** {escape(message)}" for label, message in problems), "",
                  "To fix this, edit the text of this issue (open the **⋯** menu at the top right of your submission "
                  "and select **Edit**). Keep the headings as they are. The checks run again when you save."]
    else:
        lines += [f"Thanks for your submission, @{login}! It's ready for review in #{pr}. An approver will comment "
                  "there if they have questions.", "",
                  "To change something before then, edit the text of this issue and the pull request will update."]
    return "\n".join(lines) + "\n"


def set_output(**values):
    path = os.environ.get("GITHUB_OUTPUT")
    for name, value in values.items():
        print(f"{name}={value}")
        if path:
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{name}={value}\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    convert = commands.add_parser("convert", help="write the record and the pull request's text")
    convert.add_argument("issue", type=Path)
    convert.add_argument("--output", type=Path, required=True, help="directory for pr_title.txt and pr_body.md")
    comment = commands.add_parser("comment", help="print the comment for the issue")
    comment.add_argument("issue", type=Path)
    comment.add_argument("--pr", type=int, required=True)
    comment.add_argument("--locked", action="store_true",
                         help="someone edited the pull request directly, so it wasn't updated")
    args = parser.parse_args()

    issue = json.loads(args.issue.read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    form = load_form()
    record = build_record(issue, form, schema)

    if args.command == "comment":
        problems = find_problems(record, form, schema)
        sys.stdout.write(issue_comment(issue["user"]["login"], problems, args.pr, args.locked))
        return 0

    if not is_submission(parse_answers(issue["body"], form), form):
        print("This issue wasn't written with the Issue Form.")
        set_output(submission="false")
        return 0
    path = SCENARIOS_DIR / f"{record['id']}.yaml"
    if path.exists():
        print(f"{path.name} is already published.")
        set_output(submission="false")
        return 0

    path.write_text(to_yaml(record), encoding="utf-8")
    args.output.mkdir(parents=True, exist_ok=True)
    (args.output / "pr_title.txt").write_text(pr_title(record), encoding="utf-8")
    (args.output / "pr_body.md").write_text(pr_body(issue, record), encoding="utf-8")
    set_output(submission="true", path=f"registry/scenarios/{path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
