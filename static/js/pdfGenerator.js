function generatePDF() {
    const { jsPDF } = window.jspdf;
    const doc = new jsPDF();
    const accent = [0, 123, 255];
    const pageWidth = doc.internal.pageSize.getWidth();

    // Header band
    doc.setFillColor.apply(doc, accent);
    doc.rect(0, 0, pageWidth, 24, 'F');
    doc.setTextColor(255, 255, 255);
    doc.setFontSize(18);
    doc.setFont(undefined, 'bold');
    doc.text('Precipitation Forecast Report', 14, 15);
    doc.setFont(undefined, 'normal');
    doc.setFontSize(10);
    doc.text('Generated ' + new Date().toLocaleString(), 14, 21);
    doc.setTextColor(0, 0, 0);

    var y = 32;
    if (dailySummary) {
        y = addSummaryBlockToPDF(doc, dailySummary, y, pageWidth);
    }

    captureMapImage().then(function(capture) {
        if (capture) {
            var maxWidth = pageWidth - 28;
            var maxHeight = 150;
            var imgWidth = maxWidth;
            var imgHeight = imgWidth * (capture.height / capture.width);
            if (imgHeight > maxHeight) {
                imgHeight = maxHeight;
                imgWidth = imgHeight * (capture.width / capture.height);
            }
            var x = 14 + (maxWidth - imgWidth) / 2;
            doc.addImage(capture.dataUrl, 'PNG', x, y, imgWidth, imgHeight);
            y += imgHeight + 10;
        } else {
            doc.setFontSize(10);
            doc.setTextColor(150);
            doc.text('(Map image unavailable)', 14, y);
            doc.setTextColor(0, 0, 0);
            y += 8;
        }
        generateTableForPDF(doc, y);
    });
}

function addSummaryBlockToPDF(doc, summary, startY, pageWidth) {
    var margin = 14;
    var maxWidth = pageWidth - margin * 2;
    var y = startY;

    doc.setFontSize(11);
    doc.setFont(undefined, 'bold');
    doc.text('Daily Summary', margin, y);
    y += 6;

    doc.setFont(undefined, 'normal');
    doc.setFontSize(9);
    var headlineLines = doc.splitTextToSize(summary.headline, maxWidth);
    doc.text(headlineLines, margin, y);
    y += headlineLines.length * 4.5 + 2;

    var maxListed = 6;
    if (summary.notable_events.length > 0) {
        summary.notable_events.slice(0, maxListed).forEach(function(e) {
            var label = (e.exceeds_max ? '≥' : '') + e.ari_years + '-yr';
            var line = '• ' + e.name + ' (' + e.installation + '): Day ' + e.day + ' ' +
                e.qpf_in.toFixed(2) + ' in vs ' + e.threshold_in.toFixed(2) + ' in (' + label + ')';
            var lines = doc.splitTextToSize(line, maxWidth - 4);
            doc.text(lines, margin + 4, y);
            y += lines.length * 4.5;
        });
        if (summary.notable_events.length > maxListed) {
            doc.setTextColor(120);
            doc.text('...and ' + (summary.notable_events.length - maxListed) + ' more (see table below)', margin + 4, y);
            doc.setTextColor(0, 0, 0);
            y += 4.5;
        }
    } else if (summary.closest_call) {
        var cc = summary.closest_call;
        var line = 'Closest to notable: ' + cc.name + ' (' + cc.installation + ') at ' +
            Math.round(cc.pct_of_1yr) + '% of the 1-yr threshold.';
        doc.setTextColor(120);
        var lines = doc.splitTextToSize(line, maxWidth);
        doc.text(lines, margin, y);
        y += lines.length * 4.5;
        doc.setTextColor(0, 0, 0);
    }

    y += 3;
    doc.setDrawColor(220);
    doc.line(margin, y, pageWidth - margin, y);
    return y + 8;
}

// Temporarily strips the raster basemap and page chrome, then rasterizes the
// map div. Raster tiles from a cross-origin tile server generally don't
// survive dom-to-image (canvas tainting), so only the vector overlays
// (forecast polygons, watershed outlines, gage markers) are captured.
function captureMapImage() {
    var mapEl = document.getElementById('map');
    var hadBaseLayer = map.hasLayer(baseLayer);
    if (hadBaseLayer) map.removeLayer(baseLayer);

    var addedForecastLayers = [];
    for (var day in forecastLayers) {
        if (!map.hasLayer(forecastLayers[day])) {
            map.addLayer(forecastLayers[day]);
            addedForecastLayers.push(day);
        }
    }

    mapEl.classList.add('map-capturing');
    map.invalidateSize();

    function restore() {
        if (hadBaseLayer) map.addLayer(baseLayer);
        addedForecastLayers.forEach(function(day) { map.removeLayer(forecastLayers[day]); });
        mapEl.classList.remove('map-capturing');
        map.invalidateSize();
    }

    return new Promise(function(resolve) {
        // One frame to let the layer changes above repaint before capture.
        requestAnimationFrame(function() {
            setTimeout(function() {
                var width = mapEl.clientWidth;
                var height = mapEl.clientHeight;
                domtoimage.toPng(mapEl, { width: width, height: height, bgcolor: '#ffffff' })
                    .then(function(dataUrl) {
                        restore();
                        resolve({ dataUrl: dataUrl, width: width, height: height });
                    })
                    .catch(function(error) {
                        console.error('Error capturing map:', error);
                        restore();
                        resolve(null);
                    });
            }, 200);
        });
    });
}

function hexToRgbArray(hex) {
    var v = parseInt(hex.slice(1), 16);
    return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
}

function severityCellForPDF(worst) {
    var color = worst ? ariColor(worst.ari_years) : null;
    if (!color) {
        return { content: severityLabel(worst), styles: { fontSize: 7.5, textColor: 150, halign: 'center' } };
    }
    var label = severityLabel(worst) + (worst.warning ? ' !' : '');
    return { content: label, styles: { fillColor: hexToRgbArray(color), textColor: 255, fontStyle: 'bold', halign: 'center' } };
}

function generateTableForPDF(doc, startY) {
    const accent = [0, 123, 255];

    // Prepare data - only locations with precipitation > 0
    const tableData = [];
    for (var installationName in watershedData) {
        if (watershedData.hasOwnProperty(installationName)) {
            var shapefiles = watershedData[installationName];
            for (var shapefileName in shapefiles) {
                if (shapefiles.hasOwnProperty(shapefileName)) {
                    var locations = shapefiles[shapefileName];
                    locations.forEach(function(location) {
                        // Only include if any day has precipitation > 0
                        if (location.avg_qpf_day1 > 0 || location.avg_qpf_day2 > 0 || location.avg_qpf_day3 > 0) {
                            var worst = maxSeverity([location.severity_day1, location.severity_day2, location.severity_day3]);
                            tableData.push([
                                installationName.replace('_Watersheds', ''),
                                location.name,
                                {
                                    content: location.avg_qpf_day1.toFixed(2),
                                    styles: location.avg_qpf_day1 > 0.01 ? { fontStyle: 'bold' } : {}
                                },
                                {
                                    content: location.avg_qpf_day2.toFixed(2),
                                    styles: location.avg_qpf_day2 > 0.01 ? { fontStyle: 'bold' } : {}
                                },
                                {
                                    content: location.avg_qpf_day3.toFixed(2),
                                    styles: location.avg_qpf_day3 > 0.01 ? { fontStyle: 'bold' } : {}
                                },
                                severityCellForPDF(worst)
                            ]);
                        }
                    });
                }
            }
        }
    }

    doc.setFontSize(12);
    doc.setFont(undefined, 'bold');
    doc.text('Watershed QPF Summary (inches)', 14, startY);
    doc.setFont(undefined, 'normal');
    startY += 6;

    if (tableData.length === 0) {
        doc.setFontSize(10);
        doc.setTextColor(120);
        doc.text('No significant precipitation forecast for the loaded watersheds.', 14, startY);
        doc.setTextColor(0, 0, 0);
    } else {
        doc.autoTable({
            head: [['Installation', 'Location', 'Day 1 QPF', 'Day 2 QPF', 'Day 3 QPF', 'Max Severity']],
            body: tableData,
            startY: startY,
            styles: {
                fontSize: 9,
                cellPadding: 3
            },
            headStyles: {
                fillColor: accent,
                textColor: 255,
                fontStyle: 'bold'
            },
            alternateRowStyles: {
                fillColor: [244, 246, 248]
            }
        });
    }

    var pageCount = doc.internal.getNumberOfPages();
    var pageWidth = doc.internal.pageSize.getWidth();
    var pageHeight = doc.internal.pageSize.getHeight();
    for (var i = 1; i <= pageCount; i++) {
        doc.setPage(i);
        doc.setFontSize(8);
        doc.setTextColor(150);
        doc.text('Page ' + i + ' of ' + pageCount, pageWidth - 14, pageHeight - 8, { align: 'right' });
    }

    const today = new Date().toLocaleDateString();
    doc.save(`precipitation-forecast-${today.replace(/\//g, '-')}.pdf`);
}
