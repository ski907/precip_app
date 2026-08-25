// Renders the daily summary returned by /analyze (see app.py: build_daily_summary).
// Doubles as a preview of the plain-text digest that could eventually be emailed.

function eventBadgeHtml(event) {
    var color = ariColor(event.ari_years) || '#495057';
    var label = (event.exceeds_max ? '≥' : '') + event.ari_years + '-yr';
    return '<span class="severity-badge" style="background:' + color + '">' + label + '</span>';
}

function renderSummary(summary) {
    var section = document.getElementById('summarySection');
    var content = document.getElementById('summaryContent');
    var textEl = document.getElementById('summaryText');
    if (!summary) {
        section.style.display = 'none';
        return;
    }

    var html = '<p class="summary-headline">' + summary.headline + '</p>';

    if (summary.notable_events.length > 0) {
        html += '<ul class="summary-events">';
        summary.notable_events.forEach(function(e) {
            html += '<li>' + eventBadgeHtml(e) + ' <strong>' + e.name + '</strong> (' + e.installation + ')' +
                ' — Day ' + e.day + ': ' + e.qpf_in.toFixed(2) + ' in vs ' + e.threshold_in.toFixed(2) + ' in threshold</li>';
        });
        html += '</ul>';
    } else if (summary.closest_call) {
        var cc = summary.closest_call;
        html += '<p class="summary-note">Closest to notable: <strong>' + cc.name + '</strong> (' + cc.installation + ') at ' +
            Math.round(cc.pct_of_1yr) + '% of the 1-yr threshold — data was retrieved and compared, nothing crossed it.</p>';
    }

    if (summary.no_data_watersheds > 0) {
        html += '<p class="summary-note">' + summary.no_data_watersheds + ' watershed(s) had no Atlas 14 threshold data and were not evaluated.</p>';
    }

    content.innerHTML = html;
    textEl.textContent = summary.text;
    section.style.display = 'block';
}
