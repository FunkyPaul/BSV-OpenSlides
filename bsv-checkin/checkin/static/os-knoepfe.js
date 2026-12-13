/* BSV: Knöpfe „Einlass“ und „Einrichtung“ in der Kopfzeile von OpenSlides.
 *
 * Wird von nginx in die OpenSlides-Seite eingebunden. Fragt /__checkin/api/rechte,
 * ob der angemeldete Account Account-Admin (Einlass) bzw. Organisations-Admin
 * (Einrichtung) ist, und setzt die Knöpfe links neben das Konto-Symbol.
 * OpenSlides selbst bleibt unverändert; fehlt die Kopfzeile, passiert nichts.
 */
(function () {
    'use strict';
    var BAR = '.global-headbar .flex-center';
    var LINKS = [
        { key: 'einlass', href: '/__checkin/helfer', icon: 'how_to_reg', label: 'Einlass' },
        { key: 'einrichtung', href: '/__checkin/einrichtung', icon: 'settings_suggest', label: 'Einrichtung' }
    ];
    var rights = null;
    var lastAsk = 0;
    var asking = false;
    var hadBar = false;
    var queued = false;

    function addStyle() {
        var s = document.createElement('style');
        s.textContent =
            '.bsv-knoepfe{display:flex;gap:4px;margin-right:4px;align-items:center}' +
            '.bsv-knopf{display:inline-flex;align-items:center;gap:4px;height:36px;padding:0 10px;' +
            'border-radius:18px;color:inherit;text-decoration:none;font:500 14px/1 inherit;' +
            'border:1px solid currentColor;opacity:.9;white-space:nowrap}' +
            '.bsv-knopf:hover,.bsv-knopf:focus-visible{opacity:1;background:rgba(255,255,255,.15)}' +
            '.bsv-knopf .material-icons{font-size:20px}' +
            '@media (max-width:700px){.bsv-knopf .bsv-text{display:none}.bsv-knopf{padding:0 7px}}';
        document.head.appendChild(s);
    }

    function ask() {
        if (asking) return;
        asking = true;
        lastAsk = Date.now();
        fetch('/__checkin/api/rechte', { credentials: 'same-origin', cache: 'no-store' })
            .then(function (r) { return r.ok ? r.json() : null; })
            .then(function (d) { rights = d; })
            .catch(function () { rights = null; })
            .then(function () { asking = false; render(); });
    }

    function render() {
        var bar = document.querySelector(BAR);
        if (!bar) return;
        var box = bar.querySelector('.bsv-knoepfe');
        var wanted = LINKS.filter(function (l) { return rights && rights[l.key]; });
        var sig = wanted.map(function (l) { return l.key; }).join(',');
        if (!sig) {
            if (box) box.remove();
            return;
        }
        if (box && box.getAttribute('data-sig') === sig) return;
        if (box) box.remove();
        box = document.createElement('div');
        box.className = 'bsv-knoepfe';
        box.setAttribute('data-sig', sig);
        wanted.forEach(function (l) {
            var a = document.createElement('a');
            a.className = 'bsv-knopf';
            a.href = l.href;
            a.target = '_blank';
            a.rel = 'noopener';
            a.title = l.label + ' (BSV Check-in) öffnen';
            a.innerHTML = '<span class="material-icons notranslate" aria-hidden="true">' + l.icon +
                '</span><span class="bsv-text">' + l.label + '</span>';
            box.appendChild(a);
        });
        bar.insertBefore(box, bar.firstChild);
    }

    function tick() {
        queued = false;
        var hasBar = !!document.querySelector(BAR);
        // Kopfzeile neu da (Seite geladen, gerade angemeldet, Konto gewechselt) oder Zeit abgelaufen
        if (hasBar && (!hadBar || Date.now() - lastAsk > 120000)) ask();
        hadBar = hasBar;
        render();
    }

    function start() {
        addStyle();
        new MutationObserver(function () {
            if (!queued) {
                queued = true;
                setTimeout(tick, 300);
            }
        }).observe(document.body, { childList: true, subtree: true });
        tick();
    }

    if (document.body) start();
    else document.addEventListener('DOMContentLoaded', start);
})();
