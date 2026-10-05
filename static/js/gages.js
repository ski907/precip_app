// USGS stream gage markers: loads the gage list from /gages and, when a
// marker is clicked, fetches the past week of readings from /gage_data/<site>.

var gageIcon = L.divIcon({
    className: 'gage-marker',
    html: '<div class="gage-marker-dot"></div>',
    iconSize: [16, 16],
    iconAnchor: [8, 8]
});

var _gageMap = null;
var _gageMarkers = []; // currently-plotted gage markers, so a refresh can clear them first

function loadGages(map, forceRefresh) {
    _gageMap = map;
    var url = '/gages' + (forceRefresh ? '?refresh=1' : '');

    fetch(url)
        .then(function(response) { return response.json(); })
        .then(function(gages) {
            _gageMarkers.forEach(function(marker) { map.removeLayer(marker); });
            _gageMarkers = [];

            gages.forEach(function(gage) {
                var marker = L.marker([gage.lat, gage.lon], { icon: gageIcon }).addTo(map);
                _gageMarkers.push(marker);
                var popupId = 'gage-popup-' + gage.site_no;
                var usgsUrl = 'https://waterdata.usgs.gov/monitoring-location/' + gage.site_no + '/';
                marker.bindPopup(
                    '<div class="gage-popup" id="' + popupId + '">' +
                        '<strong>' + gage.name + '</strong><br>' +
                        '<span class="gage-meta">USGS ' + gage.site_no +
                            ' &middot; <a href="' + usgsUrl + '" target="_blank" rel="noopener">view on USGS site</a></span>' +
                        '<div class="gage-popup-body">Loading past week of data&hellip;</div>' +
                    '</div>',
                    { minWidth: 640, maxWidth: 680 }
                );
                marker.on('popupopen', function() {
                    loadGageData(gage.site_no, popupId);
                });
            });
        })
        .catch(function(error) {
            console.error('Error loading gages:', error);
        });
}

function refreshGages() {
    if (_gageMap) {
        loadGages(_gageMap, true);
    }
}

function loadGageData(siteNo, popupId) {
    var container = document.getElementById(popupId);
    if (!container) return;
    var body = container.querySelector('.gage-popup-body');

    fetch('/gage_data/' + siteNo)
        .then(function(response) { return response.json(); })
        .then(function(data) {
            if (!container.isConnected) return; // popup was closed before this resolved
            if (data.error || !data.series || data.series.length === 0) {
                body.innerHTML = '<em>No data available for the past week.</em>';
                return;
            }

            body.innerHTML = '';
            data.series.forEach(function(series) {
                body.appendChild(renderSeries(series));
            });
        })
        .catch(function(error) {
            console.error('Error loading gage data:', error);
            if (container.isConnected) {
                body.innerHTML = '<em>Error loading data.</em>';
            }
        });
}

function renderSeries(series) {
    var wrapper = document.createElement('div');
    wrapper.className = 'gage-series';

    var points = series.values
        .map(function(v) { return { t: v.dateTime, v: parseFloat(v.value) }; })
        .filter(function(p) { return !isNaN(p.v); });

    var latest = series.values[series.values.length - 1];

    var title = document.createElement('div');
    title.className = 'gage-series-title';
    title.textContent = series.label;
    wrapper.appendChild(title);

    if (latest) {
        var latestEl = document.createElement('div');
        latestEl.className = 'gage-latest';
        latestEl.textContent = 'Latest: ' + parseFloat(latest.value).toFixed(2) + ' ' + series.unit +
            ' (' + new Date(latest.dateTime).toLocaleString() + ')';
        wrapper.appendChild(latestEl);
    }

    if (points.length > 1) {
        wrapper.appendChild(drawSparkline(points, series.unit));
    }

    return wrapper;
}

function formatShortDate(time) {
    var d = new Date(time);
    return (d.getMonth() + 1) + '/' + d.getDate();
}

// "Nice" round number near the given raw number (1/2/5 * 10^n steps).
function niceNumber(value, round) {
    var exponent = Math.floor(Math.log10(value));
    var fraction = value / Math.pow(10, exponent);
    var niceFraction;

    if (round) {
        if (fraction < 1.5) niceFraction = 1;
        else if (fraction < 3) niceFraction = 2;
        else if (fraction < 7) niceFraction = 5;
        else niceFraction = 10;
    } else {
        if (fraction <= 1) niceFraction = 1;
        else if (fraction <= 2) niceFraction = 2;
        else if (fraction <= 5) niceFraction = 5;
        else niceFraction = 10;
    }
    return niceFraction * Math.pow(10, exponent);
}

// Nicely-rounded axis bounds and step (e.g. 0.1, 0.5, 1, 2, 5, 10 ft) for ~maxTicks gridlines.
function niceScale(min, max, maxTicks) {
    var rawRange = (max - min) || Math.abs(min) * 0.1 || 1;
    var range = niceNumber(rawRange, false);
    var step = niceNumber(range / (maxTicks - 1), true);
    var niceMin = Math.floor(min / step) * step;
    var niceMax = Math.ceil(max / step) * step;
    var decimals = Math.max(0, -Math.floor(Math.log10(step)));
    return { min: niceMin, max: niceMax, step: step, decimals: decimals };
}

function drawSparkline(points, unit) {
    var width = 600;
    var height = 220;
    var padding = { top: 14, right: 16, bottom: 30, left: 56 };
    var plotWidth = width - padding.left - padding.right;
    var plotHeight = height - padding.top - padding.bottom;

    var canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    canvas.className = 'gage-sparkline';

    var ctx = canvas.getContext('2d');
    var values = points.map(function(p) { return p.v; });
    var rawMin = Math.min.apply(null, values);
    var rawMax = Math.max.apply(null, values);
    var scale = niceScale(rawMin, rawMax, 6);
    var range = (scale.max - scale.min) || 1;

    var t0 = new Date(points[0].t).getTime();
    var t1 = new Date(points[points.length - 1].t).getTime();
    var timeRange = (t1 - t0) || 1;

    function xForTime(time) {
        return padding.left + ((new Date(time).getTime() - t0) / timeRange) * plotWidth;
    }
    function yFor(v) {
        return padding.top + plotHeight - ((v - scale.min) / range) * plotHeight;
    }

    ctx.font = '11px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';

    // y-axis gridlines + labels at nice increments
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
    ctx.fillText(unit, 2, padding.top - 4);

    // x-axis: a gridline + tick label for each calendar day in range
    var dayTicks = [];
    var d = new Date(t0);
    d.setHours(0, 0, 0, 0);
    if (d.getTime() < t0) d.setDate(d.getDate() + 1);
    while (d.getTime() <= t1) {
        dayTicks.push(d.getTime());
        d = new Date(d.getTime() + 24 * 60 * 60 * 1000);
    }
    if (dayTicks.length === 0) {
        dayTicks = [t0, t1];
    }

    ctx.textAlign = 'center';
    ctx.textBaseline = 'top';
    dayTicks.forEach(function(tick) {
        var x = xForTime(tick);
        ctx.strokeStyle = '#223041';
        ctx.beginPath();
        ctx.moveTo(x, padding.top);
        ctx.lineTo(x, height - padding.bottom);
        ctx.stroke();
        ctx.strokeStyle = '#3a4d61';
        ctx.beginPath();
        ctx.moveTo(x, height - padding.bottom);
        ctx.lineTo(x, height - padding.bottom + 4);
        ctx.stroke();
        ctx.fillStyle = '#7c8ba0';
        ctx.fillText(formatShortDate(tick), x, height - padding.bottom + 6);
    });

    // axis lines
    ctx.strokeStyle = '#3a4d61';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(padding.left, padding.top);
    ctx.lineTo(padding.left, height - padding.bottom);
    ctx.lineTo(width - padding.right, height - padding.bottom);
    ctx.stroke();

    // data line
    ctx.strokeStyle = '#22d3ee';
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    points.forEach(function(p, i) {
        var x = xForTime(p.t);
        var y = yFor(p.v);
        if (i === 0) {
            ctx.moveTo(x, y);
        } else {
            ctx.lineTo(x, y);
        }
    });
    ctx.stroke();

    return canvas;
}
