// Depth-duration-frequency reference popup: fetches /atlas14/<dam_id> and renders a
// table + chart of the NOAA Atlas 14 thresholds a watershed's QPF is compared against,
// with the current forecast overlaid for context.
// Reuses niceScale()/niceNumber() from gages.js for the y-axis.

var ATLAS14_DURATION_COLORS = { 24: '#22d3ee', 48: '#f59f00', 72: '#e8590c' };
var ATLAS14_QPF_COLORS = { day1: '#dbe4ee', day2: '#9fb1c4', day3: '#7c8ba0' };

function openAtlas14Modal(damId, damName, qpfByDay) {
    var overlay = document.getElementById('atlas14Overlay');
    var titleEl = document.getElementById('atlas14Title');
    var bodyEl = document.getElementById('atlas14Body');

    titleEl.textContent = damName || damId;
    bodyEl.innerHTML = '<div class="atlas14-subtitle">Loading NOAA Atlas 14 precipitation-frequency data&hellip;</div>';
    overlay.style.display = 'flex';

    fetch('/atlas14/' + encodeURIComponent(damId))
        .then(function(response) { return response.json(); })
        .then(function(data) {
            if (data.error) {
                bodyEl.innerHTML = '<div class="atlas14-subtitle">' + data.error + '</div>';
                return;
            }
            bodyEl.innerHTML = '';
            var subtitle = document.createElement('div');
            subtitle.className = 'atlas14-subtitle';
            subtitle.textContent = 'Dam ID ' + damId + ' · NOAA Atlas 14 point precipitation frequency estimates, dashed lines show the current forecast';
            bodyEl.appendChild(subtitle);
            bodyEl.appendChild(buildAtlas14Chart(data, qpfByDay));
            bodyEl.appendChild(buildAtlas14Table(data, qpfByDay));
        })
        .catch(function(error) {
            console.error('Error loading Atlas14 data:', error);
            bodyEl.innerHTML = '<div class="atlas14-subtitle">Error loading precipitation-frequency data.</div>';
        });
}

function closeAtlas14Modal() {
    document.getElementById('atlas14Overlay').style.display = 'none';
}

document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape') closeAtlas14Modal();
});

function buildAtlas14Table(data, qpfByDay) {
    var durationKeys = Object.keys(data.durations).map(Number).sort(function(a, b) { return a - b; });
    var ariSet = {};
    durationKeys.forEach(function(d) {
        data.durations[d].forEach(function(row) { ariSet[row.ari_years] = true; });
    });
    var ariYears = Object.keys(ariSet).map(Number).sort(function(a, b) { return a - b; });
    var maxQpf = qpfByDay ? Math.max.apply(null, Object.keys(qpfByDay).map(function(k) { return qpfByDay[k] || 0; })) : 0;

    var table = document.createElement('table');
    table.className = 'atlas14-table';
    var thead = '<thead><tr><th>Recurrence Interval</th>' +
        durationKeys.map(function(d) { return '<th>' + d + '-hr (in)</th>'; }).join('') +
        '</tr></thead>';

    var rows = ariYears.map(function(ari) {
        var exceeded = false;
        var cells = durationKeys.map(function(d) {
            var row = data.durations[d].filter(function(r) { return r.ari_years === ari; })[0];
            var precip = row ? row.precip_in : null;
            if (d === 24 && precip !== null && maxQpf >= precip) exceeded = true;
            return '<td>' + (precip !== null ? precip.toFixed(2) : '—') + '</td>';
        }).join('');
        return '<tr' + (exceeded ? ' class="exceeded"' : '') + '><td>' + ari + '-yr</td>' + cells + '</tr>';
    }).join('');

    table.innerHTML = thead + '<tbody>' + rows + '</tbody>';
    return table;
}

function buildAtlas14Chart(data, qpfByDay) {
    var durationKeys = Object.keys(data.durations).map(Number).sort(function(a, b) { return a - b; });
    var width = 640, height = 280;
    var padding = { top: 16, right: 96, bottom: 34, left: 50 };
    var plotWidth = width - padding.left - padding.right;
    var plotHeight = height - padding.top - padding.bottom;

    var canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    canvas.className = 'atlas14-chart';
    var ctx = canvas.getContext('2d');

    var allPrecip = [];
    var allAri = [];
    durationKeys.forEach(function(d) {
        data.durations[d].forEach(function(row) {
            allPrecip.push(row.precip_in);
            allAri.push(row.ari_years);
        });
    });
    var qpfValues = qpfByDay ? Object.keys(qpfByDay).map(function(k) { return qpfByDay[k] || 0; }) : [];
    var maxVal = Math.max.apply(null, allPrecip.concat(qpfValues, [0.1]));
    var scale = niceScale(0, maxVal * 1.05, 6);

    var ariTicks = allAri.filter(function(v, i, arr) { return arr.indexOf(v) === i; }).sort(function(a, b) { return a - b; });
    var logMin = Math.log10(Math.min.apply(null, ariTicks));
    var logMax = Math.log10(Math.max.apply(null, ariTicks));

    function xFor(ari) {
        return padding.left + ((Math.log10(ari) - logMin) / ((logMax - logMin) || 1)) * plotWidth;
    }
    function yFor(v) {
        return padding.top + plotHeight - ((v - scale.min) / ((scale.max - scale.min) || 1)) * plotHeight;
    }

    ctx.font = '11px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';

    // y-axis gridlines + labels
    ctx.strokeStyle = '#223041';
    ctx.fillStyle = '#7c8ba0';
    ctx.lineWidth = 1;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    for (var v = scale.min; v <= scale.max + scale.step / 2; v += scale.step) {
        var y = yFor(v);
        ctx.beginPath();
        ctx.moveTo(padding.left, y);
        ctx.lineTo(width - padding.right, y);
        ctx.stroke();
        ctx.fillText(v.toFixed(scale.decimals), padding.left - 8, y);
    }
    ctx.textAlign = 'left';
    ctx.fillText('in', 2, padding.top - 4);

    // x-axis gridlines + labels (log scale on recurrence interval)
    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    ariTicks.forEach(function(ari) {
        var x = xFor(ari);
        ctx.strokeStyle = '#223041';
        ctx.beginPath();
        ctx.moveTo(x, padding.top);
        ctx.lineTo(x, height - padding.bottom);
        ctx.stroke();
        ctx.fillStyle = '#7c8ba0';
        ctx.fillText(ari + '-yr', x, height - padding.bottom + 6);
    });

    // axis lines
    ctx.strokeStyle = '#3a4d61';
    ctx.beginPath();
    ctx.moveTo(padding.left, padding.top);
    ctx.lineTo(padding.left, height - padding.bottom);
    ctx.lineTo(width - padding.right, height - padding.bottom);
    ctx.stroke();

    // forecast QPF reference lines (dashed), one per day, only for days with rain
    if (qpfByDay) {
        Object.keys(qpfByDay).forEach(function(key) {
            var val = qpfByDay[key];
            if (!val || val <= 0) return;
            var y = yFor(val);
            ctx.save();
            ctx.setLineDash([4, 3]);
            ctx.strokeStyle = ATLAS14_QPF_COLORS[key] || '#9fb1c4';
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(padding.left, y);
            ctx.lineTo(width - padding.right, y);
            ctx.stroke();
            ctx.restore();
            ctx.fillStyle = ATLAS14_QPF_COLORS[key] || '#9fb1c4';
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText(key.replace('day', 'Day ') + ': ' + val.toFixed(2) + ' in', width - padding.right + 6, y);
        });
    }

    // one curve per duration (currently just 24-hr; 48/72-hr appear automatically once in the data)
    durationKeys.forEach(function(d, idx) {
        var color = ATLAS14_DURATION_COLORS[d] || '#dbe4ee';
        var rows = data.durations[d].slice().sort(function(a, b) { return a.ari_years - b.ari_years; });

        ctx.strokeStyle = color;
        ctx.lineWidth = 2;
        ctx.beginPath();
        rows.forEach(function(row, i) {
            var x = xFor(row.ari_years);
            var y = yFor(row.precip_in);
            if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
        });
        ctx.stroke();

        ctx.fillStyle = color;
        rows.forEach(function(row) {
            var x = xFor(row.ari_years);
            var y = yFor(row.precip_in);
            ctx.beginPath();
            ctx.arc(x, y, 2.5, 0, Math.PI * 2);
            ctx.fill();
        });

        if (durationKeys.length > 1) {
            var legendY = padding.top + 8 + idx * 14;
            ctx.strokeStyle = color;
            ctx.lineWidth = 2;
            ctx.beginPath();
            ctx.moveTo(width - padding.right + 6, legendY);
            ctx.lineTo(width - padding.right + 22, legendY);
            ctx.stroke();
            ctx.fillStyle = '#9fb1c4';
            ctx.textAlign = 'left';
            ctx.textBaseline = 'middle';
            ctx.fillText(d + '-hr', width - padding.right + 26, legendY);
        }
    });

    return canvas;
}
