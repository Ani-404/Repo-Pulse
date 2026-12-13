'use strict';
const $ = id => document.getElementById(id);
const tabs = [...document.querySelectorAll('nav button')];
const results = $('results');
const examples = fetch('/static/examples.json').then(r => r.json()).catch(() => null);
const saved = new Map();
let page, current;

const dark = localStorage.getItem('theme') === 'dark';
document.documentElement.classList.toggle('dark', dark);
$('theme').onclick = () => {
  const on = document.documentElement.classList.toggle('dark');
  localStorage.setItem('theme', on ? 'dark' : 'light');
};

function el(tag, text, className) {
  const item = document.createElement(tag);
  if (text != null) item.textContent = text;
  if (className) item.className = className;
  return item;
}

function link(text, path, style) {
  const a = el('a', text, style);
  a.href = 'https://github.com/' + path;
  a.target = '_blank';
  a.rel = 'noopener noreferrer';
  return a;
}

function date(value) {
  return value ? new Date(value).toLocaleDateString('en-GB', {
    day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC'
  }) : '—';
}

const discovery = $('discover').querySelector('form');
function repositoryMode() {
  const value = discovery.elements.query.value.trim();
  const repo = /^(?:https?:\/\/|(?:www\.)?github\.com\/|[\w.-]+\/[\w.-]+\/?$)/i.test(value);
  discovery.elements.language.hidden = repo;
  discovery.querySelector('button').textContent = repo ? 'Analyze repo' : 'Find issues';
  return repo;
}
discovery.elements.query.oninput = repositoryMode;

function analyze(repo, label = 'good first issue') {
  discovery.elements.query.value = repo;
  discovery.elements.label.value = label;
  switchTo('discover', false);
  discovery.requestSubmit();
  window.scrollTo(0, 0);
}
$('try-repo').onclick = () => analyze('fastapi/fastapi');
function findIssues(repo, report = false) {
  const btn = el('button', report ? 'Analyze repo →' : 'Find issues →', 'action');
  btn.onclick = () => analyze(repo, report ? 'good first issue' : '');
  return btn;
}

function showIssues(issues, inReport = false) {
  if (!inReport) $('heading').textContent = issues.length + (issues.length === 1 ? ' open issue' : ' open issues');
  if (!issues.length) {
    results.append(el('div', 'No matches. Try a broader keyword or choose Any label.', 'message'));
    return;
  }
  for (const i of issues) {
    const article = el('article');
    const meta = el('div', null, 'meta');
    meta.append(link(i.repo, i.repo), '#' + i.number, '· Updated ' + date(i.updated));
    if (!inReport) meta.append(findIssues(i.repo, true));
    const tags = el('div', null, 'meta');
    const friendly = label => /^(good first issue|help wanted)$/i.test(label);
    const labels = [...i.labels].sort((a,b) => Number(friendly(b)) - Number(friendly(a)));
    for (const label of labels.slice(0, 3)) tags.append(el('span', label, friendly(label) ? 'tag good' : 'tag'));
    tags.append(el('span', i.comments + (i.comments === 1 ? ' comment' : ' comments')));
    article.append(meta, link(i.title + ' ↗', i.repo + '/issues/' + i.number, 'title'), tags);
    results.append(article);
  }
  $('note').textContent = inReport ? 'Check the discussion and confirm scope before starting work.' :
    'Sorted by recent updates. Check the issue discussion before starting work.';
}

function showReport(r) {
  $('heading').textContent = 'Contribution report';
  const box = el('section', null, 'report');
  const header = el('div', null, 'report-head');
  header.append(link(r.repo + ' ↗', r.repo), badge(r));
  box.append(header, el('h3', r.verdict), el('p', r.reason));

  const grid = el('dl');
  function metric(name, value, context) {
    const cell = el('div');
    const detail = el('dd');
    detail.append(value ?? '—');
    cell.append(el('dt', name), detail, el('small', context));
    grid.append(cell);
  }
  function merges(name, stats) {
    const value = stats?.closed ? Math.round(stats.merged * 100 / stats.closed) + '%' : null;
    metric(name, value, !stats ? 'No data' : stats.closed ?
      stats.merged + ' of ' + stats.closed + ' closed PRs merged' : 'No qualifying closed PRs');
  }
  const replies = r.responses;
  const h = replies?.median_hours;
  const duration = h == null ? null : h < 1/60 ? '<1 min' : h < 1 ? Math.round(h * 60) + ' min' :
    h < 48 ? Number(h.toFixed(1)) + ' h' : Number((h / 24).toFixed(1)) + ' days';
  metric('Median first team reply', duration, replies?.checked ?
    'Replies on ' + replies.responded + ' of ' + replies.checked + ' PRs checked' : 'No eligible threads checked');
  merges('External PR merge rate', r.external);
  merges('First-time PR merge rate', r.first_time);
  metric('Active team members', r.sample ? replies?.maintainers : null, 'Observed in the last 90 days');
  metric('Good first issues', r.good_first, 'Open and unassigned');
  let guide = r.guide_checked ? 'Not found' : 'Unknown';
  if (r.guide?.startsWith('https://github.com/')) {
    guide = link('Read guide ↗', r.guide.slice('https://github.com/'.length));
  }
  metric('Contribution guide', guide, 'GitHub community profile');
  metric('Last push', date(r.pushed), 'Repository activity');
  metric('PRs sampled', r.sample, 'Up to 30 newest submissions');
  const details = el('details');
  details.append(el('summary', 'How these numbers are calculated'),
    el('p', 'External PRs exclude team members, bots and current drafts. Rates use closed PRs only. We check up to three authors and count their first PR only when it appears in this sample.'),
    el('p', 'We check five recent external PRs at most, skipping open PRs under two days old. The median includes only PRs with a team comment or review. Active team members are owners, members and collaborators observed submitting or responding to PRs. Other maintainers may be missing.'),
    link('Inspect recent pull requests ↗', r.repo + '/pulls?q=is%3Apr+sort%3Acreated-desc'));
  if (r.checked_prs?.length) {
    const checked = el('p', 'Reply sample ');
    for (const n of r.checked_prs) checked.append(link('#' + n, r.repo + '/pull/' + n), ' ');
    details.append(checked);
  }
  box.append(grid, details);
  for (const warning of r.warnings) box.append(el('small', warning, 'warning'));
  results.append(box);
  if (r.status === 'Archived') return;
  const title = !r.label && r.good_first === 0 ? 'Other unassigned issues' :
    r.label === 'good first issue' ? 'Good first issues' : r.label ? 'Help wanted' : 'Unassigned issues';
  results.append(el('h3', title, 'issue-heading'));
  if (r.issues === null) results.append(el('div', 'Issue search is temporarily unavailable.', 'message'));
  else if (!r.issues.length) results.append(el('div', r.label ? 'No matches. Try Any label.' :
    'No open, unassigned issues were found.', 'message'));
  else showIssues(r.issues, true);
}

function badge(row) {
  const style = row.status === 'Recent' ? 'good' : row.status === 'Unknown' ? '' : 'warn';
  return el('span', row.status, 'status ' + style);
}

function table(rows) {
  const grid = el('table');
  rows.forEach((values, i) => {
    const tr = grid.insertRow();
    values.forEach((value, j) => {
      const cell = el(i && j ? 'td' : 'th');
      cell.append(value ?? '—');
      tr.append(cell);
    });
  });
  results.append(grid);
}

function showCompare(rows) {
  $('heading').textContent = 'Side by side';
  const fields = [
    ['GitHub project', r => link(r.repo + ' ↗', r.repo)],
    ['Activity', r => r.error || badge(r)],
    ['Last push', r => date(r.pushed)],
    ['Latest release', r => r.release && (r.release + ' · ' + date(r.released))],
    ['Issues closed', r => r.sample ? r.closed + ' of ' + r.sample : null],
    ['License', r => r.license], ['Stars', r => r.stars?.toLocaleString()],
    ['Contribute', r => !r.error && r.status !== 'Archived' ? findIssues(r.repo) : null]
  ];
  table(fields.map(([title, get]) => [title, ...rows.map(get)]));
  $('note').textContent = 'Closure is measured on up to 50 issues from the latest 100 issues and PRs. A dash means no data. Releases are from GitHub.';
}

function showAudit(data) {
  $('heading').textContent = data.registry + ' dependencies';
  table([['Package','Repository','Last push','Activity','Contribute'], ...data.packages.map(r =>
    [r.package, r.repo ? link(r.repo + ' ↗', r.repo) : null, date(r.pushed), r.error || badge(r),
      r.repo && r.status !== 'Archived' ? findIssues(r.repo) : null])]);
  $('note').textContent = (data.skipped ? data.skipped + ' skipped or over the limit. ' : '') +
    'This checks repository maintenance only. Versions and security vulnerabilities are outside this check.';
}

function render(data, source) {
  results.replaceChildren();
  $('source').textContent = source;
  $('note').textContent = '';
  if (page === 'discover' && !Array.isArray(data)) showReport(data);
  else ({discover:showIssues, compare:showCompare, audit:showAudit})[page](data);
  if (page !== 'discover') $('note').append(' Recent = pushed within 30 days. Quiet = 180+ days. Check activity = 31–179 days.');
}

function message(title, text) {
  $('heading').textContent = title;
  $('source').textContent = $('note').textContent = '';
  results.replaceChildren(el('div', text, 'message'));
}

async function switchTo(tab, refresh = true) {
  current?.abort();
  page = tab;
  for (const button of tabs) {
    const active = button.dataset.tab === tab;
    $(button.dataset.tab).hidden = !active;
    button.setAttribute('aria-pressed', String(active));
  }
  if (!refresh) return;
  if (saved.has(tab)) return render(saved.get(tab), 'Live lookup · cached 5 min');
  const sample = await examples;
  if (page !== tab || saved.has(tab)) return;
  if (sample) render(sample[tab], 'Example · ' + date(sample.date));
  else message('Ready', 'Use the form above to load live data.');
}

async function submit(event) {
  event.preventDefault();
  const form = event.target;
  const values = Object.fromEntries(new FormData(form));
  let body = values;
  let route = page;
  if (page === 'compare') body = {repos:[values.first, values.second]};
  if (page === 'discover') {
    const query = values.query.trim();
    if (repositoryMode()) {
      route = 'report';
      body = {repo:query, label:values.label};
    }
  }
  current?.abort();
  current = new AbortController();
  const {signal} = current;
  message('Looking up data…', 'Reading public project records.');
  try {
    const r = await fetch('/api/' + route, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body), signal
    });
    const data = await r.json();
    if (signal.aborted) return;
    if (!r.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'Check your input and try again.');
    saved.set(page, data);
    render(data, 'Live lookup · cached 5 min');
  } catch (error) {
    if (!signal.aborted) message('Could not load results', error.message);
  }
}

$('file').onchange = async event => {
  const file = event.target.files[0];
  if (!file) return;
  if (file.size > 65536) {
    event.target.value = '';
    $('filename').textContent = 'Choose a file under 64 KB.';
    $('audit').querySelector('textarea').value = '';
    return;
  }
  $('audit').querySelector('textarea').value = await file.text();
  $('filename').textContent = file.name;
};
$('reset').onclick = () => {
  $(page).querySelector('form').reset();
  if (page === 'discover') repositoryMode();
  if (page === 'audit') $('filename').textContent = 'requirements.txt or package.json';
  saved.delete(page);
  switchTo(page);
};
tabs.forEach(button => {button.onclick = () => switchTo(button.dataset.tab);});
document.querySelectorAll('form').forEach(form => {form.onsubmit = submit;});
switchTo('discover');
