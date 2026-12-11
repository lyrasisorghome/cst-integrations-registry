// Filters the search page's results in the browser.
//
// The page lists every integration in its HTML, so it works without
// JavaScript. This script shows the search form, hides the results that don't
// match, re-sorts them, and keeps the filters in the URL (?source=DSpace&q=oai)
// so searches can be bookmarked and shared.

const form = document.getElementById("search-form");
const list = document.getElementById("results");
const count = document.getElementById("result-count");
const empty = document.getElementById("no-results");

// Lowercase and strip accents, so "Universite" finds "Université".
const fold = (s) => s.normalize("NFD").replace(/\p{Diacritic}/gu, "").toLowerCase();
const plural = (n) => `${n} integration${n === 1 ? "" : "s"}`;

if (list) {
  const records = JSON.parse(document.getElementById("search-data").textContent);
  for (const r of records) r.text = fold(r.text);
  const items = new Map([...list.children].map((li) => [li.dataset.id, li]));
  const filters = [...form.querySelectorAll("select[data-field]")];
  const { q, sort } = form.elements;
  const controls = [q, ...filters, sort];

  const sorters = {
    title: (a, b) => a.title.localeCompare(b.title),
    updated: (a, b) => b.updated_date.localeCompare(a.updated_date),
  };

  function matches(record, terms) {
    for (const select of filters) {
      if (!select.value) continue;
      const value = record[select.dataset.field];
      if (Array.isArray(value) ? !value.includes(select.value) : value !== select.value) return false;
    }
    return terms.every((term) => record.text.includes(term));
  }

  function update() {
    const terms = fold(q.value).split(/\s+/).filter(Boolean);
    let shown = records.filter((r) => matches(r, terms));
    if (sorters[sort.value]) shown = shown.toSorted(sorters[sort.value]);

    const visible = new Set(shown.map((r) => r.id));
    for (const [id, li] of items) li.hidden = !visible.has(id);
    for (const r of shown) list.append(items.get(r.id));

    list.hidden = shown.length === 0;
    empty.hidden = shown.length > 0;
    count.textContent = shown.length === records.length
      ? plural(records.length)
      : `Showing ${shown.length} of ${plural(records.length)}`;

    const params = new URLSearchParams();
    for (const control of controls) if (control.value) params.set(control.name, control.value);
    const query = params.toString();
    history.replaceState(null, "", query ? `?${query}` : location.pathname);
  }

  // Restore filters from the URL, ignoring values that aren't options.
  const params = new URLSearchParams(location.search);
  for (const control of controls) {
    const value = params.get(control.name) ?? "";
    if (control.tagName === "SELECT" && ![...control.options].some((o) => o.value === value)) continue;
    control.value = value;
  }

  let typing;
  q.addEventListener("input", () => {
    clearTimeout(typing);
    typing = setTimeout(update, 250);
  });
  form.addEventListener("change", (event) => {
    if (event.target !== q) update();
  });
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    update();
  });
  // Reset fires before the fields are cleared.
  form.addEventListener("reset", () => setTimeout(update));

  form.hidden = false;
  update();
}
