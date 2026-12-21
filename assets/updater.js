/* Na een app-update: wacht tot de server na de herstart weer antwoordt en laad de pagina opnieuw.
 * Aangestuurd door de clientside callback updater.watch met de status uit de store 'update-watch'. */
window.dash_clientside = Object.assign({}, window.dash_clientside, {
    updater: {
        watch: function (state) {
            if (state === 'restarting' && !window.updaterTimer) {
                var wentDown = false;
                window.updaterTimer = setInterval(function () {
                    fetch('/_dash-layout', { cache: 'no-store' }).then(function (r) {
                        if (r.ok && wentDown) { location.reload(); }
                    }).catch(function () { wentDown = true; });
                }, 2000);
            }
            return window.dash_clientside.no_update;
        }
    }
});
