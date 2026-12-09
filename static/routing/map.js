/* Shared Leaflet rendering for the planner demo and the stored-map page. */
(function () {
  "use strict";

  var DEFAULT_TILE_URL =
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}";
  var DEFAULT_ATTRIBUTION =
    'Tiles &copy; <a href="https://www.esri.com/">Esri</a> &mdash; Esri, HERE, Garmin, ' +
    '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';

  function mapConfig() {
    var el = document.getElementById("map-config");
    if (!el) { return {}; }
    try {
      return JSON.parse(el.textContent);
    } catch (err) {
      return {};
    }
  }

  function esc(value) {
    return String(value == null ? "" : value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function money(value) {
    var n = Number(value);
    return "$" + (isFinite(n) ? n.toFixed(2) : "--");
  }

  function price(value) {
    var n = Number(value);
    return "$" + (isFinite(n) ? n.toFixed(3) : "--");
  }

  function num(value, digits) {
    var n = Number(value);
    return isFinite(n) ? n.toLocaleString(undefined, {
      minimumFractionDigits: digits, maximumFractionDigits: digits
    }) : "--";
  }

  function stopPopup(stop) {
    var s = stop.station || {};
    return (
      '<div style="min-width:210px">' +
      "<strong>#" + esc(stop.sequence) + " " + esc(s.name) + "</strong><br>" +
      '<span style="color:#555">' + esc(s.city) + ", " + esc(s.state) + "</span><br>" +
      (s.address ? '<span style="color:#777;font-size:12px">' + esc(s.address) + "</span><br>" : "") +
      "<hr style='margin:6px 0;border:0;border-top:1px solid #ddd'>" +
      "Price: <strong>" + price(stop.price_per_gallon) + "/gal</strong><br>" +
      "Buy: <strong>" + num(stop.gallons, 2) + " gal</strong> = " + money(stop.cost) + "<br>" +
      "Route mile: " + num(stop.mile, 0) + "<br>" +
      "Tank after: " + num(stop.tank_after_gallons, 1) + " gal (" +
      num(stop.range_after_miles, 0) + " mi range)" +
      (stop.detour_miles ? "<br><span style='color:#777'>" + num(stop.detour_miles, 1) + " mi off route</span>" : "") +
      "</div>"
    );
  }

  function endpointIcon(color) {
    return L.divIcon({
      className: "",
      html: '<div class="endpoint" style="background:' + color + '"></div>',
      iconSize: [16, 16],
      iconAnchor: [8, 8]
    });
  }

  function stopIcon(sequence) {
    return L.divIcon({
      className: "",
      html: '<div class="stop-num">' + esc(sequence) + "</div>",
      iconSize: [24, 24],
      iconAnchor: [12, 12]
    });
  }

  window.RouteMap = {
    draw: function (elementId, plan) {
      var el = document.getElementById(elementId);
      if (!el) { return null; }
      if (el._routeMap) {
        el._routeMap.remove();
        el._routeMap = null;
      }

      var config = mapConfig();
      var map = L.map(el, { scrollWheelZoom: true });
      el._routeMap = map;
      L.tileLayer(config.tileUrl || DEFAULT_TILE_URL, {
        maxZoom: Number(config.maxZoom) || 19,
        subdomains: config.subdomains || "abc",
        detectRetina: false,
        attribution: config.attribution || DEFAULT_ATTRIBUTION
      }).addTo(map);

      var routeLayer = L.geoJSON(plan.route.geometry, {
        style: { color: "#4f8cff", weight: 5, opacity: 0.9, lineJoin: "round" }
      }).addTo(map);

      var bounds = routeLayer.getBounds();

      var start = plan.resolved.start;
      var finish = plan.resolved.finish;
      L.marker([start.latitude, start.longitude], { icon: endpointIcon("#22c55e") })
        .addTo(map)
        .bindPopup("<strong>Start</strong><br>" + esc(start.label));
      L.marker([finish.latitude, finish.longitude], { icon: endpointIcon("#ef4444") })
        .addTo(map)
        .bindPopup("<strong>Finish</strong><br>" + esc(finish.label));

      (plan.fuel.stops || []).forEach(function (stop) {
        var s = stop.station || {};
        if (!isFinite(Number(s.latitude)) || !isFinite(Number(s.longitude))) { return; }
        var marker = L.marker([Number(s.latitude), Number(s.longitude)], {
          icon: stopIcon(stop.sequence)
        }).addTo(map).bindPopup(stopPopup(stop));
        marker.bindTooltip(
          "#" + stop.sequence + " " + s.name + " · " + price(stop.price_per_gallon),
          { direction: "top", offset: [0, -12] }
        );
      });

      if (bounds.isValid()) {
        map.fitBounds(bounds, { padding: [28, 28] });
      } else {
        map.setView([39.5, -98.35], 4);
      }
      setTimeout(function () { map.invalidateSize(); }, 60);
      return map;
    }
  };
})();
