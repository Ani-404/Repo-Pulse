'use strict';
const $ = id => document.getElementById(id);
const tabs = [...document.querySelectorAll('nav button')];
const results = $('results');
const examples = fetch('/static/examples.json').then(r => r.json()).catch(() => null);
const saved = new Map();
function lookupSource() {
  return page === 'compare' ? 'Live lookup · estimates refresh every 6 h' : 'Live lookup · cached 5 min';
}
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

function analyze(repo) {
  discovery.elements.query.value = repo;
  discovery.elements.label.value = 'good first issue';
  switchTo('discover', false);
  discovery.requestSubmit();
  window.scrollTo(0, 0);
}
$('try-repo').onclick = () => analyze('fastapi/fastapi');
function reportButton(repo, label = 'View report →') {
  const btn = el('button', label, 'action');
  btn.onclick = () => analyze(repo);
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
    if (!inReport) meta.append(reportButton(i.repo, 'Worth contributing? →'));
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

async function showReportEstimate(report, panel) {
  panel.append(el('small', 'Checking 90 days of pull requests…'));
  if (!report.reply) {
    current = new AbortController();
    const {signal} = current;
    try {
      const response = await fetch('/api/reply', {
        method:'POST', headers:{'Content-Type':'application/json'},
        body:JSON.stringify({repo:report.repo}), signal
      });
      const reply = await response.json();
      if (signal.aborted) return;
      if (!response.ok) throw Error();
      report.reply = reply;
    } catch {
      if (!signal.aborted) panel.replaceChildren(el('small', 'Reply estimate unavailable. See the sampled PRs below.'));
      return;
    }
  }
  panel.replaceChildren(replyEstimate(report));
  const probability = report.reply.probability;
  if (probability != null) {
    panel.append(el('small', probability < 0.5
      ? 'You may wait over a week. Ask who can review your PR before you start.'
      : 'A reply can include a request for changes. Merge rates are shown below.'));
  }
}

function showReport(r) {
  $('heading').textContent = 'Contribution report';
  const box = el('section', null, 'report');
  const header = el('div', null, 'report-head');
  header.append(link(r.repo + ' ↗', r.repo), badge(r));
  const summary = el('div', null, 'report-summary');
  const decision = el('div');
  decision.append(header, el('h3', r.verdict), el('p', r.reason));
  summary.append(decision);
  if (r.status !== 'Archived') {
    const estimate = el('div', null, 'report-estimate');
    const panel = el('div');
    estimate.append(el('b', 'Team reply within 7 days'), panel);
    summary.append(estimate);
    showReportEstimate(r, panel);
  }
  box.append(summary);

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

function replyEstimate(row) {
  const r = row.reply;
  if (!r || r.probability == null) {
    return el('small', r?.reason || (row.status === 'Archived' ? 'Archived project' : 'History unavailable'));
  }
  const percent = n => Math.round(n * 100) + '%';
  const box = el('div', null, 'forecast');
  const tag = r.replay_pr ? 'Historical replay' : 'Live estimate';
  const stamp = el('small', tag + ' · ' + date(r.as_of), r.replay_pr ? 'warning' : '');
  const bar = el('div', null, 'meter');
  const fill = el('div');
  fill.style.width = percent(r.probability);
  bar.append(fill);
  box.append(stamp, el('strong', percent(r.probability)), bar);
  box.append(el('small', 'Earlier replies: ' + r.replies + ' of ' + r.checked + ' PRs'));
  const details = el('details');
  details.append(el('summary', 'Why this estimate?'));
  if (r.replay_pr) {
    details.append(el('p', r.reason + ' Inputs are frozen just before this PR opened.'),
      link('View PR #' + r.replay_pr + ' ↗', row.repo + '/pull/' + r.replay_pr));
  }
  for (const driver of r.drivers) {
    const up = driver.effect > 0;
    details.append(el('div', (up ? '↑ ' : '↓ ') + driver.label, up ? 'positive' : 'negative'));
  }
  details.append(el('p', 'Arrows show what raised or lowered the model estimate.'),
    el('p', 'Observed reply rate: ' + percent(r.replies / r.checked) + ' (95% interval ' +
      r.observed_interval.map(percent).join('–') + '). This range describes prior PRs only.'),
    el('small', 'Gradient boosting · trained on PRs before ' + date(r.trained_before)));
  box.append(details);
  return box;
}

function showCompare(rows) {
  $('heading').textContent = 'Side by side';
  const fields = [
    ['GitHub project', r => link(r.repo + ' ↗', r.repo)],
    ['7-day team reply', replyEstimate],
    ['Activity', r => r.error || badge(r)],
    ['Last push', r => date(r.pushed)],
    ['Latest release', r => r.release && (r.release + ' · ' + date(r.released))],
    ['Issues closed', r => r.sample ? r.closed + ' of ' + r.sample : null],
    ['License', r => r.license], ['Stars', r => r.stars?.toLocaleString()],
    ['Contribution report', r => !r.error && r.status !== 'Archived' ? reportButton(r.repo) : null]
  ];
  table(fields.map(([title, get]) => [title, ...rows.map(get)]));
  $('note').textContent = 'Estimates use 90 days of PR history. A reply can include an approval or a request for changes. Issue counts cover up to 50 recent issues.';
  if (rows.some(r => r.reply?.replay_pr)) {
    $('note').prepend('Historical replays show past conditions. Compare dates before drawing conclusions. ');
  }
}

function render(data, source) {
  results.replaceChildren();
  $('source').textContent = source;
  $('note').textContent = '';
  if (page === 'compare') showCompare(data);
  else if (Array.isArray(data)) showIssues(data);
  else showReport(data);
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
  const last = saved.get(tab);
  if (last && Date.now() < last.expires) return render(last.data, lookupSource());
  saved.delete(tab);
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
  message('Looking up data…', page === 'compare' ? 'Checking 90 days of public PR activity…' : 'Reading public project records.');
  try {
    const r = await fetch('/api/' + route, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body), signal
    });
    const data = await r.json();
    if (signal.aborted) return;
    if (!r.ok) throw Error(typeof data.detail === 'string' ? data.detail : 'Check your input and try again.');
    saved.set(page, {data, expires: Date.now() + 300000});
    render(data, lookupSource());
  } catch (error) {
    if (!signal.aborted) message('Could not load results', error.message);
  }
}

$('reset').onclick = () => {
  $(page).querySelector('form').reset();
  if (page === 'discover') repositoryMode();
  saved.delete(page);
  switchTo(page);
};
tabs.forEach(button => {button.onclick = () => switchTo(button.dataset.tab);});
document.querySelectorAll('form').forEach(form => {form.onsubmit = submit;});
switchTo('discover');
