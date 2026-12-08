'use strict';

const menuToggle = document.querySelector('[data-nav-toggle]');
const overlay = document.querySelector('[data-nav-close]');

function setNavigation(open) {
    document.body.classList.toggle('nav-open', open);
    menuToggle.setAttribute('aria-expanded', String(open));
    menuToggle.setAttribute('aria-label', open ? 'Close dashboard navigation' : 'Open dashboard navigation');
    overlay.hidden = !open;
    if (open) document.querySelector('.sidebar nav a[aria-current]')?.focus();
    else menuToggle.focus();
}

menuToggle.addEventListener('click', () => setNavigation(menuToggle.getAttribute('aria-expanded') === 'false'));
overlay.addEventListener('click', () => setNavigation(false));
document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && document.body.classList.contains('nav-open')) setNavigation(false);
});

for (const form of document.querySelectorAll('[data-filter-form]')) {
    form.addEventListener('change', event => {
        if (event.target.matches('select')) form.requestSubmit();
    });
}
const tradeForm = document.querySelector('[data-trade-form]');
tradeForm?.querySelector('[name="partner"]').addEventListener('change', () => tradeForm.requestSubmit());

for (const search of document.querySelectorAll('[data-select-search]')) {
    const select = search.parentElement.nextElementSibling.querySelector('select');
    const options = [...select.options];
    search.addEventListener('input', () => {
        const selected = select.value;
        const term = search.value.trim().toLowerCase();
        select.replaceChildren(...options.filter(option => option.value === selected
            || option.textContent.toLowerCase().includes(term)));
        select.value = selected;
    });
}

for (const search of document.querySelectorAll('[data-choice-search]')) {
    const choices = [...search.parentElement.querySelectorAll('.check-list label')];
    search.addEventListener('input', () => {
        const query = search.value.trim().toLowerCase();
        for (const choice of choices) choice.hidden = !choice.textContent.toLowerCase().includes(query);
    });
}

for (const list of document.querySelectorAll('[data-injury-list]')) {
    const filter = list.querySelector('[data-injury-search]');
    const count = list.querySelector('[data-injury-count]');
    const rows = [...list.querySelectorAll('.injury-row')];
    filter.addEventListener('input', () => {
        const term = filter.value.trim().toLowerCase();
        let visible = 0;
        for (const row of rows) {
            row.hidden = !row.textContent.toLowerCase().includes(term);
            visible += Number(!row.hidden);
        }
        count.textContent = visible;
    });
}

for (const component of document.querySelectorAll('[data-table]')) {
    const body = component.querySelector('tbody');
    const rows = [...body.rows].map(row => ({row, search: row.textContent.toLowerCase()}));
    const search = component.querySelector('[data-search]');
    const count = component.querySelector('[data-row-count]');
    const pagination = component.querySelector('[data-pagination]');
    const size = 20;
    let page = 0;

    function display() {
        const term = search?.value.trim().toLowerCase() || '';
        const visible = rows.filter(entry => entry.search.includes(term));
        const active = pagination ? visible.slice(page * size, (page + 1) * size) : visible;
        const show = new Set(active);
        for (const entry of rows) entry.row.hidden = !show.has(entry);
        if (count) count.textContent = visible.length + (visible.length === 1 ? ' row' : ' rows');
        if (pagination) {
            pagination.hidden = visible.length <= size;
            pagination.querySelector('[data-page]').textContent = (page + 1) + ' / ' + Math.max(1, Math.ceil(visible.length / size));
            pagination.querySelector('[data-prev]').disabled = page === 0;
            pagination.querySelector('[data-next]').disabled = (page + 1) * size >= visible.length;
        }
    }

    search?.addEventListener('input', () => { page = 0; display(); });
    pagination?.querySelector('[data-prev]').addEventListener('click', () => { page--; display(); });
    pagination?.querySelector('[data-next]').addEventListener('click', () => { page++; display(); });
    let index = -1;
    let direction = 1;
    for (const button of component.querySelectorAll('[data-sort-column]')) {
        button.addEventListener('click', () => {
            const next = Number(button.dataset.sortColumn);
            direction = index === next ? -direction : 1;
            index = next;
            for (const th of component.querySelectorAll('th[aria-sort]')) th.removeAttribute('aria-sort');
            button.closest('th').setAttribute('aria-sort', direction > 0 ? 'ascending' : 'descending');
            rows.sort((a, b) => {
                const left = a.row.cells[index];
                const right = b.row.cells[index];
                if (left.textContent === '—') return right.textContent === '—' ? 0 : 1;
                if (right.textContent === '—') return -1;
                const order = left.dataset.number !== undefined && right.dataset.number !== undefined
                    ? Number(left.dataset.number) - Number(right.dataset.number)
                    : left.textContent.localeCompare(right.textContent, undefined, {numeric: true});
                return direction * order;
            });
            body.append(...rows.map(entry => entry.row));
            page = 0;
            display();
        });
    }
    display();
}

let plotlyLoad;
function loadPlotly() {
    plotlyLoad ??= new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = document.body.dataset.plotlyUrl;
        script.onload = () => resolve(window.Plotly);
        script.onerror = reject;
        document.head.append(script);
    });
    return plotlyLoad;
}

async function drawChart(chart) {
    if (chart.dataset.rendered) return;
    chart.dataset.rendered = 'yes';
    const target = chart.querySelector('.chart-canvas');
    try {
        const plotly = await loadPlotly();
        const spec = JSON.parse(chart.querySelector('script').textContent);
        await plotly.newPlot(target, spec.data, spec.layout, {
            responsive: true, displaylogo: false, displayModeBar: 'hover', scrollZoom: false,
        });
        new ResizeObserver(() => {
            if (target.offsetWidth > 0 && target.offsetHeight > 0) plotly.Plots.resize(target);
        }).observe(chart);
    } catch (error) {
        target.textContent = 'The interactive chart could not load.';
        console.error(error);
    }
}

for (const chart of document.querySelectorAll('.chart')) {
    const parent = chart.closest('details:not([open])');
    if (parent) parent.addEventListener('toggle', () => { if (parent.open) drawChart(chart); });
    else drawChart(chart);
}

const chatForm = document.querySelector('[data-chat-form]');
if (chatForm) {
    const question = chatForm.querySelector('textarea');
    for (const prompt of document.querySelectorAll('[data-prompt]')) {
        prompt.addEventListener('click', () => { question.value = prompt.textContent.trim(); question.focus(); });
    }
    chatForm.addEventListener('submit', () => {
        chatForm.querySelector('[data-ask-button]').disabled = true;
        chatForm.querySelector('[data-chat-status]').hidden = false;
    });
}

const job = document.querySelector('[data-job]');
const daily = document.body.dataset.section === 'daily';
const decision = document.querySelector('[data-deadline]');

function checkDeadline() {
    if (decision && Date.parse(decision.dataset.deadline) <= Date.now()) {
        decision.querySelector('[data-current-move]').hidden = true;
        decision.querySelector('[data-expired-move]').hidden = false;
    }
    for (const card of document.querySelectorAll('[data-action-deadline]')) {
        if (Date.parse(card.dataset.actionDeadline) > Date.now()) continue;
        const action = card.querySelector('[data-action-label]');
        action.textContent = 'Hold';
        action.classList.replace('add', 'alert');
        card.querySelector('[data-action-reason]').textContent = 'The action deadline passed. Refresh to verify the next move.';
        delete card.dataset.actionDeadline;
    }
}

async function checkRefresh() {
    checkDeadline();
    if ((!daily && job?.dataset.jobState !== 'running') || document.hidden) return;
    try {
        const response = await fetch(document.body.dataset.statusUrl, {cache: 'no-store'});
        if (!response.ok) return;
        const state = await response.json();
        if (job?.dataset.jobState === 'running') {
            if (job.dataset.job !== state.job || state.job_state !== 'running') window.location.reload();
        } else if (daily && state.state !== 'running' && state.run !== document.body.dataset.run) {
            window.location.reload();
        }
    } catch {
        // Keep the last published report available while the server is unreachable.
    }
}

checkDeadline();
window.setInterval(checkRefresh, job?.dataset.jobState === 'running' ? 1500 : 30000);
