from dash import dcc, html
from flask import has_request_context, request

import devices
import settings
import zones
from translations import LANGUAGE_NAMES, TRANSLATIONS

# Design tokens per thema (CSS variabelen) en componentstijlen. Alles lokaal: geen externe fonts of CDN's.
HTML_TEMPLATE = '''
<!DOCTYPE html>
<html>
    <head>
        {%metas%}
        <title>{%title%}</title>
        <link rel="icon" type="image/svg+xml" href="/assets/logo.svg">
        {%css%}
        <style>
            .theme-dark, body:has(.theme-dark) {
                --bg: #1b1f23; --panel: #24292e; --panel-2: #1f2428; --line: #343a41; --line-strong: #4a525a;
                --text: #e6e8e3; --muted: #a2a9a2; --cell: #141a17; --digit: #d4ecc9;
                --accent: #6aa8e8; --accent-ink: #0f1a26; --hover: #2c3238;
                --ok: #0ca30c; --warn: #fab219; --alarm: #e5534b; --offline: #7d838a;
                --alarm-cell: #3a1d1b; --warn-cell: #33291a;
                color-scheme: dark;
            }
            .theme-light, body:has(.theme-light) {
                --bg: #e8e9e4; --panel: #f7f7f3; --panel-2: #fbfbf8; --line: #cdd0c9; --line-strong: #a9ada5;
                --text: #1b1f23; --muted: #555c55; --cell: #dde5d6; --digit: #1e2a1b;
                --accent: #1f5fa8; --accent-ink: #ffffff; --hover: #eceee8;
                --ok: #0b8a0b; --warn: #c98500; --alarm: #d03b3b; --offline: #7d838a;
                --alarm-cell: #f6dcd9; --warn-cell: #f6ead0;
                color-scheme: light;
            }
            /* Thema-tokens ook op body: keuzelijsten en datumkiezers van Dash renderen hun uitklapmenu direct
               onder body, buiten #app-root. */
            body {
                --Dash-Stroke-Strong: var(--line-strong); --Dash-Stroke-Weak: var(--line);
                --Dash-Fill-Interactive-Strong: var(--accent); --Dash-Fill-Interactive-Weak: var(--hover);
                --Dash-Fill-Inverse-Strong: var(--panel-2); --Dash-Fill-Disabled: var(--line);
                --Dash-Fill-Primary-Hover: var(--hover); --Dash-Fill-Primary-Active: var(--hover);
                --Dash-Text-Primary: var(--text); --Dash-Text-Strong: var(--text);
                --Dash-Text-Weak: var(--muted); --Dash-Text-Disabled: var(--muted);
            }
            :root { --sans: system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, Cantarell, "Noto Sans", sans-serif;
                    --mono: ui-monospace, "DejaVu Sans Mono", "Cascadia Mono", Menlo, Consolas, monospace; }
            html, body { margin: 0; }
            body { font-family: var(--sans); }
            #app-root { min-height: 100vh; background: var(--bg); color: var(--text); font-size: 14px; }
            #app-root ::selection { background: var(--accent); color: var(--accent-ink); }
            #app-root * { box-sizing: border-box; scrollbar-color: var(--line-strong) transparent; }
            /* Velden van Dash tonen de focus zelf op hun omlijsting */
            #app-root :focus-visible:not(.dash-input-element):not(.dash-datepicker-input) {
                outline: 2px solid var(--accent); outline-offset: 2px; }
            .d { font-family: var(--mono); font-variant-numeric: tabular-nums; }

            /* Header */
            .topbar { display: flex; align-items: center; justify-content: space-between; gap: 16px; flex-wrap: wrap;
                      padding: 10px 24px; background: var(--panel); border-bottom: 1px solid var(--line); }
            .topbar-left, .topbar-right { display: flex; align-items: center; gap: 22px; flex-wrap: wrap; }
            .brand-wrap { display: flex; align-items: center; gap: 10px; }
            .brand-logo { width: 26px; height: 26px; display: block; }
            .brand { font-weight: 700; letter-spacing: .08em; text-transform: uppercase; font-size: 13px; }
            .summary { font-family: var(--mono); font-size: 12px; color: var(--muted); letter-spacing: .04em; }
            .summary .n-alarm { color: var(--alarm); } .summary .n-warn { color: var(--warn); }
            .nav { display: flex; gap: 18px; }
            .nav input, .seg input, .tabs input { position: absolute; opacity: 0; pointer-events: none; }
            .nav label { cursor: pointer; padding: 6px 0; color: var(--muted); border-bottom: 2px solid transparent; }
            .nav label:has(input:checked) { color: var(--text); border-bottom-color: var(--accent); }
            .nav label:hover, .tabs label:hover { color: var(--text); }
            .nav label:has(input:focus-visible), .seg label:has(input:focus-visible), .tabs label:has(input:focus-visible) {
                outline: 2px solid var(--accent); outline-offset: 2px; }
            .seg { display: inline-flex; border: 1px solid var(--line); }
            .seg label { cursor: pointer; padding: 5px 12px; font-size: 13px; color: var(--muted); }
            .seg label + label { border-left: 1px solid var(--line); }
            .seg label:has(input:checked) { background: var(--hover); color: var(--text); }
            .lang { width: 76px; }

            /* Pagina */
            .page { padding: 18px 24px 40px; display: grid; gap: 16px; max-width: 1600px; margin: 0 auto; }
            .page > * { min-width: 0; }
            .panel { background: var(--panel); border: 1px solid var(--line); }
            .panel-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
                          border-bottom: 1px solid var(--line); padding: 0 12px; min-height: 44px; }
            .panel-title { font-size: 12px; font-weight: 600; letter-spacing: .1em; text-transform: uppercase; color: var(--muted); padding: 12px 4px; }
            .panel-body { padding: 12px 14px; }
            .panel-foot { padding: 0 16px 12px; font-size: 12px; color: var(--muted); }
            .tabs { display: flex; flex-wrap: wrap; }
            .tabs label { cursor: pointer; padding: 12px 14px 10px; color: var(--muted); border-bottom: 2px solid transparent; }
            .tabs label:has(input:checked) { color: var(--text); border-bottom-color: var(--accent); }
            .controls { display: flex; gap: 10px; align-items: center; padding: 6px 0; }
            .controls > div:first-child { width: 230px; } .controls > div:last-child { width: 210px; }
            .st.st-inline { display: none; margin-top: 4px; }

            /* Status */
            .st { display: inline-flex; align-items: center; gap: 7px; font-family: var(--mono); font-size: 12px; white-space: nowrap; }
            .st::before { content: ""; width: 9px; height: 9px; border-radius: 50%; background: var(--st); flex: none; }
            .st-ok { --st: var(--ok); } .st-warn { --st: var(--warn); } .st-alarm { --st: var(--alarm); }
            .st-offline, .st-never { --st: var(--offline); }
            .st-sub { display: block; color: var(--muted); font-family: var(--mono); font-size: 11px; margin: 2px 0 0 16px; }

            /* Waardecellen (LCD) */
            .lcd { display: inline-block; background: var(--cell); color: var(--digit); font-family: var(--mono);
                    font-variant-numeric: tabular-nums; padding: 6px 10px; min-width: 108px; text-align: right;
                    font-size: 24px; line-height: 1.15; border: 1px solid transparent; white-space: nowrap; }
            .lcd .u { font-size: 12px; color: var(--muted); margin-left: 5px; }
            .lcd.is-alarm { background: var(--alarm-cell); border-color: var(--alarm); }
            .lcd.is-warn { background: var(--warn-cell); border-color: var(--warn); }
            .is-offline { opacity: .5; }

            /* Bord */
            .board-wrap { overflow-x: auto; }
            .board { width: 100%; border-collapse: collapse; }
            .board .th-short { display: none; }
            .board th { text-align: left; font-weight: 600; font-size: 11px; letter-spacing: .12em; text-transform: uppercase;
                        color: var(--muted); padding: 10px 12px; border-bottom: 1px solid var(--line); white-space: nowrap; }
            .board td { padding: 8px 12px; border-bottom: 1px solid var(--line); vertical-align: middle; }
            .board tr:last-child td { border-bottom: 0; }
            .board .bar { width: 4px; min-width: 4px; max-width: 4px; padding: 0; }
            .board td.bar { background: var(--st); }
            .board .name { font-weight: 600; font-size: 15px; display: flex; align-items: center; gap: 8px; }
            .board .where { font-family: var(--mono); font-size: 11px; color: var(--muted); margin-top: 2px; }
            .swatch { width: 12px; height: 3px; background: var(--series); flex: none; }
            .board .comfort { color: var(--muted); font-size: 13px; }
            .board tr.row:hover td:not(.bar) { background: var(--hover); }
            .spark { display: block; }

            /* Meters */
            .meters { display: grid; grid-template-columns: repeat(auto-fill, minmax(300px, 1fr)); gap: 14px; }
            .meter { background: var(--panel); border: 1px solid var(--line); border-top: 3px solid var(--st); padding: 14px 16px; }
            .meter-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 10px; }
            .meter-head > div:first-child { min-width: 0; flex: 1 1 auto; }
            .meter-head .st { white-space: normal; flex: 0 1 auto; max-width: 58%; align-items: flex-start; line-height: 1.35; }
            .meter-head .st::before { margin-top: 4px; }
            .meter .name { font-weight: 600; display: flex; align-items: center; gap: 8px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
            .meter .where { font-family: var(--mono); font-size: 11px; color: var(--muted); margin-top: 2px; }
            .meter-display { background: var(--cell); margin-top: 12px; padding: 12px 14px; display: grid; gap: 6px; }
            .meter-display .v1, .meter-display .v2 { font-family: var(--mono); font-variant-numeric: tabular-nums; color: var(--digit); line-height: 1.1; }
            .meter-display .v1 { font-size: 46px; } .meter-display .v2 { font-size: 28px; }
            .meter-display .u { font-size: 13px; color: var(--muted); margin-left: 6px; }
            .meter-display .is-alarm { color: var(--alarm); } .meter-display .is-warn { color: var(--warn); }
            .meter-stats .is-alarm { color: var(--alarm); font-weight: 600; } .meter-stats .is-warn { color: var(--warn); font-weight: 600; }
            .meter-stats { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 4px 14px; margin-top: 10px; font-family: var(--mono); font-size: 12px; color: var(--muted); }
            .meter-stats > span { white-space: nowrap; }
            .meter .spark { margin-top: 8px; width: 100%; }
            .empty { padding: 28px; color: var(--muted); }

            /* Mollier + historie */
            .history-bar { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; padding: 0 16px 14px; }
            .hint { color: var(--muted); font-size: 13px; }
            .draw-bar { display: grid; gap: 8px; padding: 12px 16px; border-bottom: 1px solid var(--line); background: var(--panel-2); }
            .draw-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
            .draw-actions .input { width: 220px; max-width: 100%; }
            .draw-select { width: 230px; max-width: 100%; }
            .zone-editor { position: absolute; left: 0; top: 0; pointer-events: none; overflow: visible; z-index: 5; }
            .zone-editor-shape { fill: var(--accent); fill-opacity: .14; stroke: var(--accent); stroke-width: 2; stroke-dasharray: 6 4; }
            .zone-editor-corner { fill: var(--panel); stroke: var(--accent); stroke-width: 2.5; pointer-events: all; cursor: grab; touch-action: none; }
            .zone-editor-corner:hover { fill: var(--accent); }
            .zone-editor-mid { fill: var(--accent); fill-opacity: .55; pointer-events: all; cursor: copy; touch-action: none; }
            .zone-editor-mid:hover { fill-opacity: 1; }
            @media (pointer: coarse) { .zone-editor-corner { r: 13px; } .zone-editor-mid { r: 10px; } }
            .slider-box { padding: 4px 16px 18px; }
            .slider-time { font-family: var(--mono); font-size: 15px; margin-bottom: 8px; }

            /* Knoppen en velden */
            .btn { font: inherit; font-size: 14px; font-weight: 600; padding: 8px 16px; border: 1px solid var(--line-strong);
                   background: var(--panel); color: var(--text); cursor: pointer; text-decoration: none; display: inline-block; }
            .btn:hover { background: var(--hover); }
            .btn-primary { background: var(--accent); border-color: var(--accent); color: var(--accent-ink); }
            .btn-primary:hover { background: var(--accent); filter: brightness(1.08); }
            .btn-small { padding: 5px 12px; font-size: 13px; }
            .btn-link { background: none; border: 0; color: var(--muted); padding: 4px 6px; font-weight: 400; }
            .btn-link:hover { color: var(--text); background: none; }
            .field input, .time-row input, .settings > div > input, input.input {
                font: inherit; color: var(--text); background: var(--panel-2); border: 1px solid var(--line-strong); padding: 7px 9px; border-radius: 0; }
            #app-root input::placeholder { color: var(--muted); }
            #app-root input[type=checkbox] { accent-color: var(--accent); width: 16px; height: 16px; vertical-align: middle; }
            .Select-control { background: var(--panel-2) !important; border: 1px solid var(--line-strong) !important; border-radius: 0 !important; }
            .Select-value-label, .Select-input > input { color: var(--text) !important; }
            .Select-placeholder { color: var(--muted) !important; }
            .Select-menu-outer { background: var(--panel) !important; border: 1px solid var(--line-strong) !important; border-radius: 0 !important; z-index: 30 !important; }
            .Select-option, .VirtualizedSelectOption { background: var(--panel) !important; color: var(--text) !important; }
            .Select-option.is-focused, .VirtualizedSelectFocusedOption { background: var(--hover) !important; }
            .Select-option.is-selected, .VirtualizedSelectSelectedOption { color: var(--accent) !important; font-weight: 600; }
            .Select-menu { background: var(--panel) !important; }
            .Select-arrow { border-top-color: var(--muted) !important; }
            .is-focused:not(.is-open) > .Select-control { box-shadow: 0 0 0 2px var(--accent) !important; }

            /* Slider en datumkiezer */
            .rc-slider-rail { background: var(--line) !important; }
            .rc-slider-track { background: var(--accent) !important; }
            .rc-slider-handle { border-color: var(--accent) !important; background: var(--panel) !important; }
            .rc-slider-handle, .rc-slider-handle:focus, .rc-slider-handle:active { box-shadow: none !important; }
            .rc-slider-handle:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
            .rc-slider-mark-text { color: var(--muted) !important; }
            .SingleDatePickerInput, .DateInput, .DateInput_input { background: var(--panel-2) !important; color: var(--text) !important; }
            .SingleDatePickerInput__withBorder { border: 1px solid var(--line-strong) !important; border-radius: 0 !important; }

            /* Keuzevenster */
            .modal-backdrop { position: fixed; inset: 0; background: rgba(0, 0, 0, .55); z-index: 50; overflow: auto; }
            .modal { position: relative; background: var(--panel); border: 1px solid var(--line); max-width: 600px; margin: 40px auto; padding: 24px; }
            .modal h3 { margin: 0 0 8px; font-size: 18px; }
            .modal h4 { margin: 20px 0 10px; font-size: 12px; font-weight: 600; letter-spacing: .1em; text-transform: uppercase; color: var(--muted); }
            .modal-close { position: absolute; top: 14px; right: 16px; font-size: 18px; }
            .modal-wide { max-width: 760px; }
            .update-btn { background: var(--hover); color: var(--text); border: 1px solid var(--warn); padding: 5px 12px; font-size: 13px; cursor: pointer; }
            .update-btn:hover { background: var(--line); }
            .summary-btn { background: none; border: 1px solid transparent; padding: 5px 8px; cursor: pointer; text-align: left; }
            .summary-btn:hover { border-color: var(--line); background: var(--hover); }
            .alarm-items { list-style: none; margin: 8px 0 0; padding: 0; border-top: 1px solid var(--line); }
            .alarm-item { padding: 12px 0; border-bottom: 1px solid var(--line); display: grid; gap: 6px; }
            .alarm-item.is-muted { opacity: .65; }
            .alarm-what { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 12px; }
            .alarm-when { font-family: var(--mono); font-size: 12px; color: var(--muted); }
            .alarm-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
            .alarm-actions .cfg-label { margin-right: 4px; }
            .presets { display: flex; flex-wrap: wrap; gap: 8px; }
            .time-row { display: flex; align-items: center; gap: 6px; margin: 8px 0 14px; }
            .time-row input { width: 72px; }
            .field-label { display: block; font-weight: 600; margin-bottom: 6px; }

            /* Settings */
            .settings { max-width: 1000px; padding: 20px 24px 0; }
            .settings h2 { margin: 0; font-size: 20px; }
            .settings h3 { font-size: 12px; font-weight: 600; letter-spacing: .1em; text-transform: uppercase; color: var(--muted);
                           margin: 30px 0 14px; padding-bottom: 8px; border-bottom: 1px solid var(--line); }
            .settings h4 { margin: 18px 0 6px; font-size: 14px; }
            .field { margin-bottom: 16px; max-width: 520px; }
            .field input[type=text], .field input[type=number], .field input[type=password] { width: 100%; }
            .field-hint { font-size: 12px; color: var(--muted); margin-top: 4px; white-space: pre-line; }
            .field-error { color: var(--alarm); font-weight: 600; margin-top: 4px; }
            .badge { margin-left: 8px; font-size: 11px; font-weight: 600; padding: 1px 7px; border: 1px solid var(--warn); color: var(--warn); }
            .msg { margin-top: 10px; font-weight: 600; }
            .msg-ok { color: var(--ok); font-weight: 600; margin-top: 10px; }
            .msg-err { color: var(--alarm); font-weight: 600; margin-top: 10px; }
            .locked { text-align: center; padding: 40px 20px; }
            .settings-head { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; }
            .settings-head-actions { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
            .settings-actions { position: sticky; bottom: 0; z-index: 20; background: var(--panel); border-top: 1px solid var(--line);
                                padding: 12px 0; margin-top: 24px; display: flex; align-items: center; gap: 16px; }
            .status-list { margin: 0; padding-left: 18px; font-size: 13px; }
            .status-list li { margin: 3px 0; }
            .table-actions { margin: 8px 0 4px; }

            /* Bussen, sensoren en grenswaarden: één regel velden per item, lijnen ertussen */
            .cfg-list { border-top: 1px solid var(--line); margin: 6px 0 12px; }
            .cfg-row { display: grid; grid-template-columns: repeat(auto-fill, minmax(116px, 1fr)); gap: 10px 14px;
                       align-items: end; padding: 12px 0 14px; border-bottom: 1px solid var(--line); }
            .cfg-cell { display: flex; flex-direction: column; gap: 5px; min-width: 0; }
            .cfg-cell.wide { grid-column: span 2; }
            .cfg-label { font-size: 12px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
            .cfg-cell .input { width: 100%; min-width: 0; font-variant-numeric: tabular-nums; }
            .cfg-switch { padding: 7px 0; white-space: nowrap; }
            .cfg-cell.is-invalid .cfg-label { color: var(--alarm); font-weight: 600; }
            .cfg-cell.is-invalid .input, .cfg-cell.is-invalid .dash-dropdown { outline: 2px solid var(--alarm); outline-offset: -1px; }
            .cfg-remove { justify-self: start; padding: 8px 0; }
            .cfg-remove:hover { color: var(--alarm); }
            .cfg-empty { padding: 14px 0; color: var(--muted); font-size: 13px; border-bottom: 1px solid var(--line); }
            .cfg-static { padding: 8px 0; color: var(--muted); font-size: 13px; }
            .color-option { display: inline-flex; align-items: center; gap: 8px; }
            .color-option .swatch { width: 12px; height: 12px; border-radius: 2px; }

            .site-footer { text-align: center; padding: 8px 16px 28px; font-size: 12px; color: var(--muted); }
            .site-footer a { color: var(--muted); text-underline-offset: 3px; }
            .site-footer a:hover { color: var(--text); }

            @media (max-width: 720px) {
                .topbar { padding: 10px 14px; gap: 10px; }
                .topbar-left, .topbar-right { gap: 14px; }
                .page { padding: 12px 10px 30px; }
                .summary { width: 100%; order: 3; }
                .board .col-wide { display: none; }
                .lcd { min-width: 0; font-size: 18px; padding: 5px 7px; }
                .meter-display .v1 { font-size: 38px; }
                .panel-head { padding: 0 6px; }
                .controls { width: 100%; } .controls > div:first-child, .controls > div:last-child { width: auto; flex: 1; min-width: 0; }
                .board .col-status { display: none; } .st.st-inline { display: inline-flex; }
                .board th { padding: 8px 5px; } .board .th-full { display: none; } .board .th-short { display: inline; }
                .board td { padding: 8px 5px; } .board .lcd { font-size: 16px; padding: 4px 6px; } .board .lcd .u { font-size: 10px; margin-left: 2px; }
                .board .name { font-size: 14px; }
                .tabs label { padding: 10px 9px 8px; }
                .settings { padding: 14px; }
                .cfg-row { grid-template-columns: 1fr 1fr; }
            }
        </style>
    </head>
    <body>
        {%app_entry%}
        <footer>
            {%config%}
            {%scripts%}
            {%renderer%}
        </footer>
    </body>
</html>
'''

METRICS = ['temperature', 'humidity', 'dewpoint', 'absolute_humidity', 'comfort', 'wood_emc']
METRIC_LABEL_KEYS = {'temperature': 'temperature', 'humidity': 'humidity', 'dewpoint': 'dewpoint',
                     'absolute_humidity': 'abs_humidity', 'comfort': 'comfort', 'wood_emc': 'wood_emc'}
OPTIONAL_METRICS = {'comfort': 'show_comfort', 'wood_emc': 'show_wood'}   # grootheid -> aan/uit instelling
TIME_RANGES = [('last_1min', 1), ('last_5min', 5), ('last_15min', 15), ('last_30min', 30), ('last_1hour', 60),
               ('last_6hours', 360), ('last_12hours', 720), ('last_24hours', 1440), ('last_7days', 10080),
               ('last_14days', 20160), ('last_1month', 43200), ('last_3months', 129600),
               ('last_6months', 259200), ('all_data', -1)]
PRESETS = ['5min', '10min', '30min', '1hour', '2hours', '6hours', '12hours', '24hours', '2days', 'week', 'month']


def nav_options(t):
    return [{'label': t['tab_dashboard'], 'value': 'dashboard'}, {'label': t['tab_settings'], 'value': 'settings'}]


def view_options(t):
    return [{'label': t['view_board'], 'value': 'board'}, {'label': t['view_meters'], 'value': 'meters'}]


def metric_options(t):
    return [{'label': t[METRIC_LABEL_KEYS[m]], 'value': m} for m in METRICS
            if m not in OPTIONAL_METRICS or settings.get(OPTIONAL_METRICS[m])]


def device_options(t):
    """Keuzelijst: alle devices gecombineerd + elk device"""
    return [{'label': t['opt_all_devices'], 'value': 0}] + [
        {'label': f"#{d['id']} {d['name']}", 'value': d['id']} for d in devices.list_devices()]


def mollier_style():
    return {} if settings.get('show_mollier') else {'display': 'none'}


def wood_style():
    return {} if settings.get('show_wood') else {'display': 'none'}


def wood_res_style():
    return {} if settings.get('show_wood_res') else {'display': 'none'}


def range_options(t):
    return [{'label': t[key], 'value': value} for key, value in TIME_RANGES]


THEMES = ('dark', 'light')


def current_theme():
    """Thema: keuze van deze browser (cookie van de schakelaar in de kopbalk), anders de standaard uit Settings.

    Ook de grafieken (op de server gekleurd) gebruiken dit: elke callback is een request met de cookie.
    """
    mode = request.cookies.get('theme') if has_request_context() else None
    if mode not in THEMES:
        mode = settings.get('dashboard_theme')
    return mode if mode in THEMES else 'dark'


def zone_options():
    """Keuzelijst 'Zone bewerken…' in het houtpaneel."""
    return [{'label': z['name'], 'value': z['id']} for z in zones.load()]


def level_options(t):
    return [{'label': t[f'opt_level_{level}'], 'value': level} for level in ('warning', 'alarm')]


def scope_options(t):
    return [{'label': t['opt_all_devices'], 'value': 0}] + [
        {'label': f"#{d['id']} {d['name']}", 'value': d['id']} for d in devices.list_devices()]


def zone_mode_options(t):
    return [{'label': t[f'opt_mode_{mode}'], 'value': mode} for mode in zones.MODES]


def zone_color_options(t):
    return [{'label': html.Span([html.Span(className='swatch', style={'--series': hex_color}), t[f'opt_color_{name}']],
                                className='color-option'), 'value': name} for name, hex_color in zones.COLORS.items()]


def theme_options(t):
    return [{'label': t[f'opt_dashboard_theme_{mode}'], 'value': mode} for mode in THEMES]


def create_layout():
    """Creëert de hoofdlayout (per page load: taal en weergave uit Settings, thema van deze browser)"""
    lang = settings.get('default_language')
    t = TRANSLATIONS[lang]
    theme = current_theme()
    return html.Div(id='app-root', className=f'theme-{theme}', children=[
        dcc.Location(id='url', refresh=False),
        dcc.Store(id='theme-applied'),
        dcc.Store(id='selected-language', data=lang),
        dcc.Store(id='graph-relayout-data', data={}),
        dcc.Store(id='historical-data-store'),
        dcc.Store(id='selected-range-method', data='preset'),
        dcc.Store(id='selected-range-value'),
        dcc.Interval(id='graph-update', interval=1000, n_intervals=0),
        dcc.Interval(id='update-check', interval=15 * 60 * 1000, n_intervals=0),   # nieuwe release? (ook bij laden)
        dcc.Interval(id='update-poll', interval=2000, n_intervals=0, disabled=True),   # alleen tijdens een update
        dcc.Store(id='update-watch'),
        dcc.ConfirmDialog(id='update-confirm'),

        html.Header(className='topbar', children=[
            html.Div(className='topbar-left', children=[
                html.Div(className='brand-wrap', children=[
                    html.Img(src='/assets/logo.svg', className='brand-logo', alt=''),
                    html.Span(id='brand', className='brand', children=t['app_name']),
                ]),
                dcc.RadioItems(id='main-tabs', className='nav', options=nav_options(t), value='dashboard'),
            ]),
            html.Div(className='topbar-right', children=[
                html.Span(id='update-status', className='summary'),
                html.Button(id='update-btn', className='update-btn', n_clicks=0, style={'display': 'none'}),
                html.Button(id='status-summary', className='summary summary-btn', n_clicks=0, title=t['alarms_open']),
                dcc.RadioItems(id='view-toggle', className='seg', options=view_options(t),
                               value=settings.get('dashboard_view')),
                dcc.RadioItems(id='theme-toggle', className='seg', options=theme_options(t), value=theme),
                dcc.Dropdown(id='language-selector', className='lang', clearable=False, searchable=False,
                             options=[{'label': LANGUAGE_NAMES[code], 'value': code} for code in LANGUAGE_NAMES],
                             value=lang),
            ]),
        ]),

        html.Main(id='page-dashboard', className='page', children=[
            html.Div(id='device-overview'),

            html.Section(className='panel', children=[
                html.Div(className='panel-head', children=[
                    dcc.RadioItems(id='metric-tabs', className='tabs', options=metric_options(t), value='temperature'),
                    html.Div(className='controls', children=[
                        dcc.Dropdown(id='device-selector', className='ctl-device', options=device_options(t), value=0,
                                     clearable=False),
                        dcc.Dropdown(id='time-range-dropdown', className='ctl-range', options=range_options(t),
                                     value=1440, clearable=False, searchable=False),
                    ]),
                ]),
                html.Div(className='panel-body', children=dcc.Graph(
                    id='live-graph', config={'displaylogo': False, 'displayModeBar': False}, style={'height': '380px'})),
                html.Div(id='data-count', className='panel-foot'),
            ]),

            html.Section(id='mollier-panel', className='panel', style=mollier_style(), children=[
                html.Div(className='panel-head', children=[
                    html.Span(id='label-psychrometric-chart', className='panel-title', children=t['psychrometric_chart']),
                ]),
                html.Div(className='panel-body', children=dcc.Graph(
                    id='psychrometric-chart', config={'displaylogo': False, 'displayModeBar': False})),
                html.Div(className='history-bar', children=[
                    html.Div(id='history-controls', children=html.Button(
                        t['btn_select_range'], id='open-range-modal-btn', n_clicks=0, className='btn')),
                    html.Span(id='history-hint', className='hint'),
                ]),
                html.Div(id='slider-container', className='slider-box', style={'display': 'none'}, children=[
                    html.Label(id='label-time-position', className='field-label', children=t['time_position']),
                    html.Div(id='slider-timestamp-display', className='slider-time'),
                    dcc.Slider(id='historical-time-slider', min=0, max=100, step=1, value=0, marks={},
                               tooltip={'placement': 'bottom', 'always_visible': False}, allow_direct_input=False),
                ]),
            ]),

            html.Section(id='wood-panel', className='panel', style=wood_style(), children=[
                html.Div(className='panel-head', children=[
                    html.Span(id='label-wood-chart', className='panel-title', children=t['wood_chart']),
                    html.Div(className='draw-actions', children=[
                        dcc.Dropdown(id='zone-edit-select', options=zone_options(), value=None, placeholder=t['lbl_edit_zone'],
                                     clearable=False, searchable=False, className='draw-select'),
                        html.Button(t['btn_new_zone'], id='zone-add-btn', n_clicks=0, className='btn btn-small'),
                    ]),
                ]),
                # Zone-editor: assets/zone_editor.js tekent sleepbare hoeken en middenbollen over het diagram en
                # schrijft de punten in zone-edit-points; zone-edit = {'id', 'points'} van de zone in bewerking
                dcc.Store(id='zone-edit'),
                dcc.Store(id='zone-edit-points'),
                dcc.Store(id='zone-editor-ready'),
                html.Div(id='zone-edit-bar', className='draw-bar', style={'display': 'none'}, children=[
                    html.Div(t['hint_edit_zone'], id='zone-edit-hint', className='hint'),
                    html.Div(className='draw-actions', children=[
                        dcc.Input(id='zone-edit-name', type='text', placeholder=t['lbl_zone_name'], className='input',
                                  maxLength=50),
                        dcc.Dropdown(id='zone-edit-scope', options=[], value=0, clearable=False, searchable=False,
                                     className='draw-select'),
                        dcc.Dropdown(id='zone-edit-mode', options=zone_mode_options(t), value='keep_outside',
                                     clearable=False, searchable=False, className='draw-select'),
                        dcc.Dropdown(id='zone-edit-level', options=level_options(t), value='warning',
                                     clearable=False, searchable=False, className='draw-select'),
                        dcc.Dropdown(id='zone-edit-color', options=zone_color_options(t), value='red',
                                     clearable=False, searchable=False, className='draw-select'),
                    ]),
                    html.Div(className='draw-actions', children=[
                        html.Button(t['btn_save_zone'], id='zone-save-btn', n_clicks=0, className='btn btn-primary btn-small'),
                        html.Button(t['btn_delete_zone'], id='zone-delete-btn', n_clicks=0, className='btn btn-small'),
                        html.Button(t['btn_cancel'], id='zone-cancel-btn', n_clicks=0, className='btn btn-small btn-link'),
                        html.Span(id='zone-edit-msg', className='hint'),
                    ]),
                ]),
                html.Div(className='panel-body', children=dcc.Graph(
                    id='wood-chart', config={'displaylogo': False, 'displayModeBar': False})),
            ]),

            # Houtvocht via weerstand (xylohygrometer): vochtgehalte per mux-kanaal over de tijd + alarmdrempel
            html.Section(id='wood-res-panel', className='panel', style=wood_res_style(), children=[
                html.Div(className='panel-head', children=[
                    html.Span(className='panel-title', children=t['wood_res_chart']),
                    html.Div(className='controls', children=[
                        dcc.Dropdown(id='wood-res-range', className='ctl-range', options=range_options(t),
                                     value=1440, clearable=False, searchable=False),
                    ]),
                ]),
                html.Div(className='panel-body', children=dcc.Graph(
                    id='wood-res-chart', config={'displaylogo': False, 'displayModeBar': False},
                    style={'height': '380px'})),
            ]),

            # Alarmvenster: actieve alarmen en waarschuwingen, dempen per sensor + grootheid
            html.Div(id='alarm-modal', className='modal-backdrop', style={'display': 'none'}, children=[
                html.Div(className='modal modal-wide', role='dialog', **{'aria-modal': 'true', 'aria-labelledby': 'alarm-title'},
                         children=[
                    html.H3(t['alarms_title'], id='alarm-title'),
                    html.Button('✕', id='close-alarm-modal', n_clicks=0, className='btn btn-link modal-close',
                                title=t['btn_close']),
                    html.Div(id='alarm-list'),
                ]),
            ]),

            # Keuzevenster voor de historische periode
            html.Div(id='range-modal', className='modal-backdrop', style={'display': 'none'}, children=[
                html.Div(className='modal', role='dialog', children=[
                    html.H3(id='modal-title', children=t['modal_title']),
                    html.Button('✕', id='close-range-modal-btn', n_clicks=0, className='btn btn-link modal-close',
                                title=t['btn_close']),
                    html.H4(id='label-quick-select', children=t['quick_select']),
                    html.Div(className='presets', children=[
                        html.Button(t[f'btn_{key}'], id=f'preset-{key}', n_clicks=0, className='btn btn-small')
                        for key in PRESETS]),
                    html.H4(id='label-specific-period', children=t['specific_period']),
                    html.Label(id='label-start-datetime', className='field-label', children=t['start_datetime']),
                    dcc.DatePickerSingle(id='custom-start-date', display_format='DD-MM-YYYY', placeholder=t['select_date']),
                    html.Div(className='time-row', children=[
                        dcc.Input(id='custom-start-hour', type='number', min=0, max=23, value=0, placeholder=t['hour_placeholder']),
                        html.Span(':'),
                        dcc.Input(id='custom-start-minute', type='number', min=0, max=59, value=0, placeholder='MM'),
                    ]),
                    html.Label(id='label-end-datetime', className='field-label', children=t['end_datetime']),
                    dcc.DatePickerSingle(id='custom-end-date', display_format='DD-MM-YYYY', placeholder=t['select_date']),
                    html.Div(className='time-row', children=[
                        dcc.Input(id='custom-end-hour', type='number', min=0, max=23, value=23, placeholder=t['hour_placeholder']),
                        html.Span(':'),
                        dcc.Input(id='custom-end-minute', type='number', min=0, max=59, value=59, placeholder='MM'),
                    ]),
                    html.Button(t['btn_apply'], id='apply-custom-range-btn', n_clicks=0, className='btn btn-primary'),
                ]),
            ]),
        ]),

        html.Main(id='page-settings', className='page', style={'display': 'none'}, children=[
            html.Div(id='settings-content', className='panel settings'),
        ]),

        html.Footer(className='site-footer', children=[
            'Made by ', html.A('BRDC', href='https://brdc.nl', target='_blank', rel='noopener'),
        ]),
    ])
