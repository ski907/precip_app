function severityBadgeHtml(severity) {
    var color = severity ? ariColor(severity.ari_years) : null;
    if (!color) {
        return '<span class="severity-badge severity-none">' + severityLabel(severity) + '</span>';
    }
    var warn = severity.warning ? ' &#9888;' : '';
    return '<span class="severity-badge" style="background:' + color + '">' + severityLabel(severity) + warn + '</span>';
}

// Row context for the Atlas 14 reference popup, indexed so the onclick handler
// doesn't need to serialize location data into the HTML attribute.
var _severityRowContext = [];

function severityCellHtml(location, worst) {
    var badge = severityBadgeHtml(worst);
    if (!location.dam_id) return badge;

    var idx = _severityRowContext.length;
    _severityRowContext.push({
        damId: location.dam_id,
        name: location.name,
        qpf: { day1: location.avg_qpf_day1, day2: location.avg_qpf_day2, day3: location.avg_qpf_day3 }
    });
    return '<a href="#" class="severity-link" onclick="openAtlas14ModalByIndex(' + idx + '); return false;">' + badge + '</a>';
}

function openAtlas14ModalByIndex(idx) {
    var ctx = _severityRowContext[idx];
    if (ctx) openAtlas14Modal(ctx.damId, ctx.name, ctx.qpf);
}

function generateTable(watershedData) {
    var dataTableContainer = document.getElementById('dataTableContainer');
    _severityRowContext = [];
    var tableHtml = '<table id="dataTable" class="table table-striped table-bordered"><thead><tr>' +
        '<th>Installation Name</th><th>Name</th><th>QPF Day 1</th><th>QPF Day 2</th><th>QPF Day 3</th><th>Max Severity</th>' +
        '</tr></thead><tbody>';

    for (var installationName in watershedData) {
        if (watershedData.hasOwnProperty(installationName)) {
            var shapefiles = watershedData[installationName];
            for (var shapefileName in shapefiles) {
                if (shapefiles.hasOwnProperty(shapefileName)) {
                    var locations = shapefiles[shapefileName];
                    locations.forEach(function(location, index) {
                        var layerId = `${installationName}_${shapefileName}_${index}`;
                        var worst = maxSeverity([location.severity_day1, location.severity_day2, location.severity_day3]);
                        var sortValue = -1;
                        if (worst) {
                            sortValue = (worst.ari_years !== null && worst.ari_years !== undefined)
                                ? worst.ari_years
                                : (worst.pct_of_1yr || 0) / 100;
                        }
                        tableHtml += '<tr>';
                        tableHtml += `<td>${installationName.replace('_Watersheds', '')}</td>`;
                        tableHtml += `<td><a href="#" onclick="focusMapOnWatershed('${layerId}'); return false;">${location.name}</a></td>`;
                        tableHtml += '<td>' + location.avg_qpf_day1.toFixed(2) + '</td>';
                        tableHtml += '<td>' + location.avg_qpf_day2.toFixed(2) + '</td>';
                        tableHtml += '<td>' + location.avg_qpf_day3.toFixed(2) + '</td>';
                        tableHtml += '<td data-order="' + sortValue + '">' + severityCellHtml(location, worst) + '</td>';
                        tableHtml += '</tr>';
                    });
                }
            }
        }
    }

    tableHtml += '</tbody></table>';
    dataTableContainer.innerHTML = tableHtml;

    // Initialize DataTables on the table
    $(document).ready(function() {
        $('#dataTable').DataTable({
            "pageLength": 100,
            "searching": true,   // Enable the search box
            "ordering": true     // Enable column sorting
        });
    });
}

