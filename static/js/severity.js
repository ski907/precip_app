// Shared helpers for displaying Atlas 14 recurrence-interval severity
// (see app.py: classify_severity). A severity object looks like:
//   { ari_years, threshold_in, exceeds_max, warning } or null.

var ARI_COLORS = {
    1: '#2f9e44',
    2: '#66a80f',
    5: '#f59f00',
    10: '#f76707',
    25: '#e8590c',
    50: '#e03131',
    100: '#c92a2a',
    200: '#a61e4d',
    500: '#862e9c'
};

function ariColor(ariYears) {
    if (ariYears === null || ariYears === undefined) return null;
    return ARI_COLORS[ariYears] || '#495057';
}

function severityLabel(severity) {
    if (!severity) {
        return 'No threshold data'; // dam_id has no Atlas 14 entry
    }
    if (severity.ari_years === null || severity.ari_years === undefined) {
        var pct = severity.pct_of_1yr;
        return (pct !== null && pct !== undefined) ? ('<1-yr (' + Math.round(pct) + '% of 1-yr)') : '<1-yr';
    }
    return (severity.exceeds_max ? '≥' : '') + severity.ari_years + '-yr';
}

// Worst severity across a list of severity objects/nulls: prefers the highest ARI met;
// if none met a 1-yr event, falls back to whichever is closest to it (highest pct_of_1yr),
// so a "checked, all negligible" day still surfaces something instead of going blank.
// Returns null only when there's no threshold data at all for any of the days.
function maxSeverity(severities) {
    var checked = severities.filter(function(s) { return s !== null && s !== undefined; });
    if (checked.length === 0) return null;

    var worst = null;
    checked.forEach(function(s) {
        if (s.ari_years !== null && s.ari_years !== undefined) {
            if (!worst || worst.ari_years === null || worst.ari_years === undefined || s.ari_years > worst.ari_years) {
                worst = s;
            }
        }
    });
    if (worst) return worst;

    return checked.reduce(function(best, s) {
        return (!best || (s.pct_of_1yr || 0) > (best.pct_of_1yr || 0)) ? s : best;
    }, null);
}
