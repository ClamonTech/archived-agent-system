const POLL_INTERVAL = 10000;
let lastHealth = null;

async function fetchJSON(url) {
  try {
    const res = await fetch(url);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

function timeAgo(ts) {
  if (!ts || ts === '—') return '—';
  const date = new Date(ts.replace(' ', 'T') + (ts.includes('+') ? '' : 'Z'));
  const diff = (Date.now() - date.getTime()) / 1000;
  if (diff < 60) return `${Math.floor(diff)}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

function badge(color, text) {
  return `<span class="badge ${color}">${text}</span>`;
}

function renderStats(repo) {
  return `
    <div class="stats-grid">
      <div class="stat-box">
        <div class="stat-value">${repo.total_runs}</div>
        <div class="stat-label">Total Runs</div>
      </div>
      <div class="stat-box">
        <div class="stat-value">${repo.total_failures}</div>
        <div class="stat-label">Failures</div>
      </div>
      <div class="stat-box">
        <div class="stat-value stat-solved">${repo.recent_solved}</div>
        <div class="stat-label">Recent Solved</div>
      </div>
      <div class="stat-box">
        <div class="stat-value stat-failed">${repo.recent_failed}</div>
        <div class="stat-label">Recent Failed</div>
      </div>
      <div class="stat-box">
        <div class="stat-value">${timeAgo(repo.last_run)}</div>
        <div class="stat-label">Last Run</div>
      </div>
    </div>`;
}

function renderActivityBar(events) {
  if (!events || events.length === 0) return '';

  // Aggregate by day (last 14 days)
  const byDay = {};
  events.forEach(e => {
    if (e.event !== 'run_finished') return;
    const day = (e.ts || '').slice(0, 10);
    if (!day) return;
    if (!byDay[day]) byDay[day] = { solved: 0, failed: 0 };
    byDay[day].solved += e.solved || 0;
    byDay[day].failed += e.failed || 0;
  });

  const days = Object.keys(byDay).sort().slice(-14);
  if (days.length === 0) return '';

  const maxTotal = Math.max(...days.map(d => byDay[d].solved + byDay[d].failed), 1);

  const bars = days.map(d => {
    const s = byDay[d].solved;
    const f = byDay[d].failed;
    const sh = Math.max(Math.round((s / maxTotal) * 36), s ? 2 : 0);
    const fh = Math.max(Math.round((f / maxTotal) * 36), f ? 2 : 0);
    return `
      <div class="bar-day" title="${d}: ${s} solved, ${f} failed">
        <div class="bar-segment bar-failed" style="height:${fh}px"></div>
        <div class="bar-segment bar-solved" style="height:${sh}px"></div>
      </div>`;
  }).join('');

  return `<div class="activity-bar">${bars}</div>`;
}

function renderEvent(e) {
  const ts = (e.ts || '').slice(0, 19).replace('T', ' ');
  const type = e.event || '';
  const data = Object.entries(e)
    .filter(([k]) => k !== 'ts' && k !== 'event')
    .map(([k, v]) => `${k}=${typeof v === 'object' ? JSON.stringify(v) : v}`)
    .join(', ');

  return `
    <div class="event">
      <span class="event-ts">${ts}</span>
      <span class="event-type ${type}">${type}</span>
      <span class="event-data">${data.slice(0, 120)}</span>
    </div>`;
}

function renderRepo(repo, events) {
  const healthText = repo.circuit_breaker === 'ok' ? 'healthy' : repo.circuit_breaker;
  const eventHtml = events.slice(-50).reverse().map(renderEvent).join('');

  return `
    <div class="repo-card" id="repo-${repo.repo.replace('/', '-')}">
      <div class="repo-header" onclick="toggleFeed(this)">
        <div>
          <span class="repo-name">${repo.repo}</span>
          ${badge(repo.status, healthText)}
        </div>
        <div class="repo-stats">
          <span class="stat-solved">${repo.recent_solved} solved</span>
          <span class="stat-failed">${repo.recent_failed} failed</span>
          <span class="dim">${timeAgo(repo.last_run)}</span>
        </div>
      </div>
      ${renderStats(repo)}
      ${renderActivityBar(events)}
      <div class="event-feed">${eventHtml || '<div class="dim" style="padding:12px">No events yet</div>'}</div>
    </div>`;
}

function toggleFeed(header) {
  const card = header.parentElement;
  const feed = card.querySelector('.event-feed');
  const stats = card.querySelector('.stats-grid');
  const activity = card.querySelector('.activity-bar');
  [feed, stats, activity].forEach(el => {
    if (el) el.style.display = el.style.display === 'none' ? '' : 'none';
  });
}

async function update() {
  const health = await fetchJSON('/api/health');
  if (!health) {
    document.getElementById('status-dot').className = 'dot red';
    document.getElementById('last-update').textContent = 'connection lost';
    return;
  }

  lastHealth = health;
  const overallColor = health.status === 'healthy' ? 'green'
    : health.status === 'degraded' ? 'yellow' : 'red';
  document.getElementById('status-dot').className = `dot ${overallColor}`;
  document.getElementById('last-update').textContent =
    `updated ${new Date().toLocaleTimeString()}`;

  if (!health.repos || health.repos.length === 0) {
    document.getElementById('repos').innerHTML =
      '<div class="no-repos">No repos configured. Add repos to config.yaml.</div>';
    return;
  }

  // Fetch events for each repo
  const repoHtml = [];
  for (const repo of health.repos) {
    const events = await fetchJSON(`/api/repo/${repo.repo}/events`) || [];
    repoHtml.push(renderRepo(repo, events));
  }

  document.getElementById('repos').innerHTML = repoHtml.join('');
}

// Initial load + polling
update();
setInterval(update, POLL_INTERVAL);
