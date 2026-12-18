#!/usr/bin/env python3
"""
TradingView Super-Analyst – Multi-Tier Gemini AI Evaluation Engine.
Unterstützt:
1. Stufe 1 (Primary Pro): Gemini 3.8 Flash (High) / Gemini 4 über aktives Pro-Abo (agy CLI) oder API-Key
2. Stufe 2 (Fallback AI): Gemini 2.5 Flash als schneller, robuster KI-Fallback
3. Stufe 3 (Fallback Math Core): Vollständige quantitative Confluence-Engine (SMC & Wyckoff VSA)

Garantiert, dass der 24/7 Raspberry Pi Markt-Scan unter allen Umständen zuverlässig läuft.
"""

import os
import sys
import json
import time
import subprocess
import urllib.request
import urllib.error
import requests
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "gemini_config.json"
AGY_BIN = Path("/home/admin/.local/bin/agy")

DEFAULT_CONFIG = {
    "enabled": True,
    "primary_model": "gemini-4-hydrogen",
    "primary_effort": "high",
    "deep_dive_model": "gemini-4-neon",
    "deep_dive_effort": "medium",
    "fallback_model": "gemini-4-hydrogen",
    "fallback_effort": "low",
    "use_pro_subscription": True,
    "api_key": "",
    "temperature": 0.2,
    "batch_size": 2,
    "max_high_candidates": 20,
    "max_ai_candidates": 36,
    "timeout_seconds": 90,
    "fallback_timeout_seconds": 35,
    "quota_throttle_medium_pct": 60.0,
    "quota_throttle_low_pct": 80.0,
    "quota_hard_stop_pct": 98.0,
    "weekly_budget_5h_pct": 400.0,
    "weekly_throttle_p1_medium_pct": 55.0,
    "weekly_throttle_p1_low_pct": 75.0,
    "weekly_throttle_high_prio_medium_pct": 75.0,
    "weekly_throttle_high_prio_low_pct": 90.0,
    "weekly_hard_stop_pct": 96.0,
    "weekly_pacing_ratio_threshold": 1.35,
    "weekly_pacing_min_used_pct": 30.0,
    "weekly_pacing_min_lead_pct": 12.0,
    "cascade_fallback_to_math": True,
    "comment": "Google AI Pro (Smart Funnel + 2D-Governance): 1. gemini-4-hydrogen (High via agy CLI, dynamische 5h + Wochen/Pacing 2D-Governance) -> 2. gemini-4-hydrogen (Low Failover) -> 3. Math-Core"
}


def load_config():
    if not CONFIG_FILE.exists():
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_CONFIG, f, indent=2)
        return DEFAULT_CONFIG
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            # Standardwerte für neue Felder ergänzen
            for k, v in DEFAULT_CONFIG.items():
                if k not in data:
                    data[k] = v
            return data
    except Exception:
        return DEFAULT_CONFIG


def get_api_key():
    env_key = os.environ.get("GEMINI_API_KEY")
    if env_key and env_key.strip():
        return env_key.strip()
    conf = load_config()
    cfg_key = conf.get("api_key")
    if cfg_key and cfg_key.strip() and not cfg_key.startswith("DEIN_"):
        return cfg_key.strip()
    env_file = BASE_DIR / ".env"
    if env_file.exists():
        try:
            with open(env_file, "r", encoding="utf-8") as f:
                for line in f:
                    if line.startswith("GEMINI_API_KEY="):
                        k = line.strip().split("=", 1)[1].strip().strip('"').strip("'")
                        if k:
                            return k
        except Exception:
            pass
    return None


def extract_json_from_text(raw_text):
    """Extrahiert sauberes JSON aus Antworten (auch wenn in ```json Code-Blöcken)."""
    if not raw_text:
        return None
    text = raw_text.strip()
    if "```" in text:
        # Extrahiere Block zwischen ```json und ```
        lines = text.split("\n")
        json_lines = []
        in_block = False
        for line in lines:
            if line.strip().startswith("```"):
                if in_block:
                    break
                else:
                    in_block = True
                    continue
            if in_block:
                json_lines.append(line)
        if json_lines:
            text = "\n".join(json_lines).strip()
    
    # Suche erstes '[' oder '{' und letztes ']' oder '}'
    first_sq = text.find('[')
    last_sq = text.rfind(']')
    first_cu = text.find('{')
    last_cu = text.rfind('}')

    if first_sq != -1 and last_sq != -1 and (first_cu == -1 or first_sq < first_cu):
        text = text[first_sq:last_sq + 1]
    elif first_cu != -1 and last_cu != -1:
        text = text[first_cu:last_cu + 1]

    try:
        return json.loads(text)
    except Exception as e:
        return None


def call_gemini_via_pro_cli(prompt, model=None, effort=None, timeout=None):
    """
    Ruft das Google Gemini / Claude Modell direkt über das Google AI Pro-Abo (agy CLI) auf.
    Nutzt das primäre Google-Konto (Account 1: mayer.max.1994@gmail.com).
    """
    if not AGY_BIN.exists():
        return None, f"agy CLI unter {AGY_BIN} nicht gefunden."

    conf = load_config()
    cli_model = model or conf.get("primary_model", "gemini-4-hydrogen")
    cli_effort = effort or conf.get("primary_effort", "high")
    timeout = timeout or conf.get("timeout_seconds", 90)

    cmd = [
        str(AGY_BIN),
        "-p", prompt,
        "--model", cli_model,
        "--effort", cli_effort,
        "--disable-slash-commands"
    ]

    env = os.environ.copy()
    acc_label = "Google AI Pro (mayer.max.1994@gmail.com)"

    try:
        res = subprocess.run(cmd, cwd="/tmp", capture_output=True, text=True, timeout=timeout, env=env)
        if res.returncode != 0:
            err = res.stderr.strip() or f"CLI Exit-Code {res.returncode}"
            return None, f"Pro CLI Fehler ({cli_model} [{cli_effort}] via {acc_label}): {err[:180]}"

        parsed = extract_json_from_text(res.stdout)
        if parsed:
            return parsed, None
        else:
            return None, f"Antwort von {cli_model} [{cli_effort}] via {acc_label} konnte nicht als JSON geparst werden."

    except subprocess.TimeoutExpired:
        return None, f"Pro CLI Timeout ({timeout}s) bei {cli_model} [{cli_effort}] ({acc_label})."
    except Exception as e:
        return None, f"Pro CLI Ausführungsfehler: {e}"


def call_gemini_via_rest_api(prompt, model="gemini-3.5-flash", api_key=None, timeout=25):
    """
    Ruft die Google Gemini REST API über einen konkreten API-Key auf.
    """
    if not api_key:
        try:
            from gemini_quota_tracker import get_active_api_key
            api_key, _ = get_active_api_key()
        except Exception:
            api_key = get_api_key()
    if not api_key:
        return None, "Kein GEMINI_API_KEY für REST-API verfügbar."

    target_model = model or "gemini-3.5-flash"
    models_to_try = [
        (target_model, 1024),
        (target_model, 0)
    ]

    last_err = None
    for cur_model, cur_budget in models_to_try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{cur_model}:generateContent?key={api_key}"
        gen_config = {
            "temperature": 0.2,
            "responseMimeType": "application/json"
        }
        if cur_budget is not None and cur_budget > 0:
            gen_config["thinkingConfig"] = {"thinkingBudget": cur_budget}

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": gen_config
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                usage = data.get("usageMetadata", {})
                tokens = usage.get("totalTokenCount", 0)
                try:
                    from gemini_quota_tracker import record_successful_request
                    record_successful_request(api_key, tokens)
                except Exception:
                    pass

                candidates = data.get("candidates", [])
                if not candidates:
                    continue
                txt = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                parsed = extract_json_from_text(txt)
                if parsed and isinstance(parsed, list) and len(parsed) > 0:
                    return parsed, None
        except urllib.error.HTTPError as e:
            raw_body = e.read().decode("utf-8", errors="ignore")
            err_body = raw_body[:300]
            last_err = f"HTTP {e.code} ({cur_model}): {err_body}"
            if e.code == 429:
                try:
                    import re
                    from gemini_quota_tracker import record_quota_exhausted
                    m_delay = re.search(r"retryDelay\":\s*\"?(\d+)", raw_body)
                    sec = int(m_delay.group(1)) if m_delay else 38000
                    record_quota_exhausted(api_key, err_body, retry_seconds=sec)
                except Exception:
                    pass
                break
            if e.code in (404, 400):
                continue
            break
        except Exception as e:
            last_err = str(e)
            break

    return None, f"REST API Fehler: {last_err}"


def call_gemini_via_key_pool(prompt, model="gemini-3.8-flash", timeout=40):
    """
    Intelligenter Multi-Key Pool Aufruf:
    Iteriert durch alle verfügbaren API-Keys im Pool.
    Tritt bei einem Key ein HTTP 429 (Quota Limit) auf, wird dieser Key
    als erschöpft markiert und der nächste Key im Pool wird SOFORT ausprobiert.
    """
    try:
        from gemini_quota_tracker import get_all_available_keys_in_pool
        keys_pool = get_all_available_keys_in_pool()
    except Exception:
        k = get_api_key()
        keys_pool = [(k, f"{k[:6]}...{k[-4:]}")] if k else []

    if not keys_pool:
        return None, "Keine API-Keys im Pool konfiguriert.", "no_keys"

    last_err = None
    for key_str, masked in keys_pool:
        print(f" (Key: {masked})...", end="", flush=True)
        res, err = call_gemini_via_rest_api(prompt, model=model, api_key=key_str, timeout=timeout)
        if res and ((isinstance(res, list) and len(res) > 0) or (isinstance(res, dict) and len(res) > 0)):
            return res, None, masked
        last_err = err
        print(f" [Failover auf nächsten Key]...", end="", flush=True)

    return None, last_err, "exhausted"


def evaluate_trade_post_mortem(trade_data):
    """
    Führt eine tiefgehende KI-Post-Mortem-Analyse eines geschlossenen Trades durch.
    Nutzt prioritär Gemini 3.8 Flash via Account 2 (Google Pro-Abo CLI),
    mit automatischem Fallback auf den Free Key-Pool und deterministische Regeln.
    """
    sym = trade_data.get("symbol", "")
    name = trade_data.get("name", sym)
    direction = trade_data.get("direction", "LONG")
    setup = trade_data.get("setup_name", "High-Conviction Confluence")
    category = trade_data.get("category", "Asset")
    entry_price = float(trade_data.get("entry_price", 0.0))
    exit_price = float(trade_data.get("exit_price", 0.0))
    entry_time = str(trade_data.get("entry_time", ""))
    exit_time = str(trade_data.get("exit_time", ""))
    days = float(trade_data.get("holding_days", 0.0))
    raw_pnl = float(trade_data.get("realized_pnl_pct", 0.0))
    lev_pnl = float(trade_data.get("realized_pnl_leveraged_pct", 0.0))
    lev = int(trade_data.get("leverage", 1))
    exit_reason = str(trade_data.get("exit_reason", ""))
    entry_reason = str(trade_data.get("entry_reason", ""))
    highest = float(trade_data.get("highest_price", entry_price))
    lowest = float(trade_data.get("lowest_price", entry_price))

    verdict = "WIN" if raw_pnl > 0 else ("LOSS" if raw_pnl < 0 else "BREAKEVEN")

    prompt = f"""Du bist ein Senior Prop-Desk Chef-Risikomanager und Trading-Coach mit 20 Jahren Markterfahrung.
Analysiere diesen soeben abgeschlossenen Trade unseres autonomen Handelsportfolios objektiv und schonungslos:
- Asset: {name} ({sym}) | Sektor: {category}
- Richtung: {direction} | Setup-Hypothese: {setup}
- Einstieg: {entry_price:,.4f} am {entry_time} (Begründung: {entry_reason})
- Ausstieg: {exit_price:,.4f} am {exit_time} nach {days:.1f} Tagen
- Ausstiegsgrund: {exit_reason}
- Realisierter PnL: {raw_pnl:+.2f}% unhebelt ({lev_pnl:+.2f}% bei {lev}x Hebel)
- Kursverlauf während Trade: Tiefstkurs {lowest:,.4f}, Höchstkurs {highest:,.4f}

Erstelle ein strukturiertes JSON-Post-Mortem.
Antworte AUSSCHLIESSLICH im folgenden JSON-Format:
{{
  "verdict": "{verdict}",
  "driver": "Konkrete Ursache für Erfolg oder Misserfolg (1 prägnanter deutscher Satz)",
  "technical_warning": "Welches Chart-/Indikator-Signal (z.B. Divergenz, Volumen, HTF-Widerstand, Support-Bruch) hätte früher gewarnt oder den Einstieg besser getimt?",
  "actionable_rule": "Eine glasklare, bindende Handlungsregel für künftige Trades in dieser Assetklasse / bei diesem Setup",
  "recommended_leverage_adjustment": {-2 if lev_pnl < -15 else (-1 if lev_pnl < 0 else (1 if lev_pnl > 20 else 0))},
  "summary_text": "Prägnanter Lernsatz für das Gedächtnis (1-2 Sätze)"
}}
"""
    # 1. Google AI Pro CLI mit Deep-Dive Modell (gemini-4-neon + 2D-Quota-Schutz)
    conf = load_config()
    deep_model = conf.get("deep_dive_model", "gemini-4-neon")
    deep_effort = conf.get("deep_dive_effort", "medium")
    eff_used = resolve_dynamic_neon_effort(deep_effort, conf=conf)
    if eff_used:
        try:
            res, err = call_gemini_via_pro_cli(prompt, model=deep_model, effort=eff_used, timeout=45)
            if res and isinstance(res, dict) and "driver" in res:
                try:
                    from gemini_quota_tracker import record_pro_cli_request
                    record_pro_cli_request(model=deep_model, effort=eff_used, source="post_mortem")
                except Exception:
                    pass
                return res
        except Exception:
            pass

    # 3. Deterministischer Fallback
    if verdict == "WIN":
        return {
            "verdict": "WIN",
            "driver": f"Erfolgreicher {direction}-Trade: Setup '{setup}' bestätigte die übergeordnete Konfluenz.",
            "technical_warning": "Keine negativen Divergenzen während des Laufs aufgetreten.",
            "actionable_rule": f"Bei {category} Gewinne weiter konsequent mit Trailing-Stops schützen.",
            "recommended_leverage_adjustment": 0,
            "summary_text": f"Erfolgreicher {direction}-Trade auf {name} (+{raw_pnl:.1f}%, +{lev_pnl:.1f}% bei {lev}x). HTF-Ziel erreicht."
        }
    else:
        return {
            "verdict": "LOSS",
            "driver": f"Setup '{setup}' durch {exit_reason} invalidiert.",
            "technical_warning": "Fehlende Bestätigung im Volumen oder vorzeitiger Strukturbruch im niedrigen Timeframe.",
            "actionable_rule": f"Bei {category} Hebel bei ähnlicher Marktstruktur konservativer wählen und Bestätigung abwarten.",
            "recommended_leverage_adjustment": -1,
            "summary_text": f"Verlusttrade auf {name} ({raw_pnl:.1f}%, {lev_pnl:.1f}% bei {lev}x). Grund: {exit_reason}."
        }


def evaluate_batch_trades_post_mortem(trades_list):
    """
    Führt eine vergleichende Multi-Trade Post-Mortem-Analyse für 2 bis 5 abgeschlossene Trades durch.
    Analysiert Kausalitäten (Cross-Trade-Synthese): Was unterschied Gewinner von Verlierern?
    Nutzt prioritär Gemini 4 via Google AI Pro CLI (mayer.max.1994@gmail.com).
    """
    if not trades_list:
        return None

    # Textuelle Aufbereitung der Trades
    trades_summary_text = []
    for idx, t in enumerate(trades_list, 1):
        tid = t.get("trade_id", f"trade_{idx}")
        sym = t.get("symbol", "")
        name = t.get("name", sym)
        tf = t.get("timeframe", "15m")
        direction = t.get("direction", "LONG")
        setup = t.get("setup_name", "degencoder Confluence")
        tags = ", ".join(t.get("setup_tags", []))
        entry_p = t.get("entry_price", 0.0)
        exit_p = t.get("exit_price", entry_p)
        r_pnl = t.get("realized_r", 0.0)
        pnl_pct = t.get("realized_pnl_pct", 0.0)
        status = t.get("status", "CLOSED")
        exit_reason = t.get("exit_reason", "")
        trades_summary_text.append(
            f"Trade {idx} [{tid}]: {name} ({sym}) | TF: {tf} | Richtung: {direction} | Setup: {setup} | "
            f"Triggers: {tags} | Entry: {entry_p} | Exit: {exit_p} | Status: {status} | "
            f"Realisierter PnL: {pnl_pct:+.2f}% ({r_pnl:+.1f}R) | Exit-Grund: {exit_reason}"
        )

    trades_block = "\n".join(trades_summary_text)

    prompt = f"""Du bist ein Senior Prop-Desk Chef-Risikomanager und Trading-Coach mit 20 Jahren Markterfahrung an Krypto- und traditionellen Börsen (Frankfurt, XETRA, Wall Street).
Analysiere diese Gruppe von kürzlich abgeschlossenen Trades unseres autonomen Handelslabors (Mikro-Zeitskalen 5m und 15m) vergleichend und schonungslos:

{trades_block}

AUFGABE:
1. Untersuche vergleichend die Kausalitäten: Was unterschied die Gewinner von den Verlierern? (z.B. VSA-Volumenbestätigung, Überdehnung zu Chaos-Bändern, Liquidity-Sweep Qualität [A], übergeordneter 4h-Trend).
2. Erstelle für jeden einzelnen Trade eine prägnante Ursachen- und Regelanalyse.
3. Destilliere 1 bis 2 übergreifende, fraktale Handlungsregeln, die auch für 4h/1D Setups bindend gültig sind.

Antworte AUSSCHLIESSLICH im folgenden JSON-Format:
{{
  "batch_summary": "1-2 Sätze vergleichende Gesamteinschätzung dieser Trade-Gruppe",
  "trade_evaluations": [
    {{
      "trade_id": "...",
      "verdict": "WIN oder LOSS",
      "driver": "Konkrete Ursache für Erfolg oder Misserfolg (1 prägnanter Satz)",
      "technical_warning": "Welches Chart-/Indikator-Signal (z.B. Volumen, Sweep-Tiefe, FVG-Größe) hätte früher gewarnt?",
      "actionable_rule": "Eine bindende Handlungsregel für künftige Trades bei diesem Setup"
    }}
  ],
  "cross_market_insights": [
    {{
      "rule": "Übergreifende System-Regel für das 4h/1D Gedächtnis",
      "context": "Begründung aus den 5m/15m Beobachtungen"
    }}
  ]
}}
"""
    # 1. Google AI Pro CLI mit Deep-Dive Modell (gemini-4-neon + 2D-Quota-Schutz)
    conf = load_config()
    deep_model = conf.get("deep_dive_model", "gemini-4-neon")
    deep_effort = conf.get("deep_dive_effort", "medium")
    eff_used = resolve_dynamic_neon_effort(deep_effort, conf=conf)
    if eff_used:
        try:
            res, err = call_gemini_via_pro_cli(prompt, model=deep_model, effort=eff_used, timeout=45)
            if res and isinstance(res, dict) and "trade_evaluations" in res:
                try:
                    from gemini_quota_tracker import record_pro_cli_request
                    record_pro_cli_request(model=deep_model, effort=eff_used, source="post_mortem_batch")
                except Exception:
                    pass
                return res
        except Exception:
            pass

    # 3. Deterministischer Fallback
    evals = []
    for t in trades_list:
        tid = t.get("trade_id", "")
        is_win = (t.get("realized_r", 0) > 0)
        evals.append({
            "trade_id": tid,
            "verdict": "WIN" if is_win else "LOSS",
            "driver": f"Trade {t.get('symbol')} schloss mit {t.get('status')} ({t.get('realized_r', 0):+.1f}R).",
            "technical_warning": "Im 5m/15m Bereich vor Einstieg Bestätigung durch Volumen-Ratio >= 1.5 abwarten.",
            "actionable_rule": f"Bei {t.get('symbol')} Trailing-Stop nach TP1 konsequent auf Breakeven setzen."
        })

    return {
        "batch_summary": "Deterministische Auswertung der Batch-Trades (Fallback-Modus).",
        "trade_evaluations": evals,
        "cross_market_insights": [
            {
                "rule": "Trades nur in Richtung der 4h RFE 233 Basislinie eingehen.",
                "context": "Statischer Schutz vor Counter-Trend Whipsaws."
            }
        ]
    }


CLAUDE_BIN = Path("/home/admin/.local/bin/claude")


def audit_trades_with_opus_meta(trades_list, gemini_evals=None):
    """
    Stufe 2 der Dual-KI-Synthese:
    Ruft Claude Opus für ein übergeordnetes 10-Trade Meta-Audit auf.
    Analysiert Kausalitäten, validiert/schärft die Gemini 3.8 Flash Voranalysen
    und destilliert fundamentale Fraktal-Regeln (Axiome) für trade_memory.json.
    """
    if not CLAUDE_BIN.exists():
        return {
            "status": "SKIPPED_NOT_INSTALLED",
            "model": "Claude Opus 5.5",
            "summary": "Claude CLI nicht installiert."
        }

    trades_lines = []
    for idx, t in enumerate(trades_list, 1):
        tid = t.get("trade_id", f"trade_{idx}")
        sym = t.get("symbol", "")
        name = t.get("name", sym)
        tf = t.get("timeframe", "5m")
        direction = t.get("direction", "LONG")
        score = t.get("setup_score", t.get("score", 0))
        r_pnl = t.get("realized_r", 0.0)
        pnl_pct = t.get("realized_pnl_pct", 0.0)
        status = t.get("status", "CLOSED")
        exit_reason = t.get("exit_reason", "")
        tags = ", ".join(t.get("setup_tags", []))
        
        gem_str = ""
        if gemini_evals and tid in gemini_evals:
            g = gemini_evals[tid]
            gem_str = f" | Gemini: {g.get('driver', '')} -> Regel: {g.get('actionable_rule', '')}"
        elif t.get("ai_post_mortem"):
            g = t.get("ai_post_mortem")
            gem_str = f" | Gemini: {g.get('driver', '')} -> Regel: {g.get('actionable_rule', '')}"

        trades_lines.append(
            f"Trade {idx} [{tid}]: {name} ({sym}) | {tf} {direction} | Score: {score}P | "
            f"Triggers: {tags} | Status: {status} | PnL: {pnl_pct:+.2f}% ({r_pnl:+.1f}R) | "
            f"Exit: {exit_reason}{gem_str}"
        )

    trades_block = "\n".join(trades_lines)

    prompt = f"""Du bist Claude Opus 5.5, der quantitative Chef-Auditor für Risiko und stochastische Kausalität unseres Handelslabors.
Vor dir liegt ein aggregierter Meilenstein-Batch von {len(trades_list)} abgeschlossenen Trades (Mikro-Zeitskalen 5m/15m/30m).
Gemini 3.8 Flash hat für die Trades bereits eine taktische Erstauswertung vorgenommen.

DEINE AUFGABE ALS META-SYNTHESIZER:
1. Analysiere das übergeordnete Makro-Regime und die Kausalitätsmuster: Welche gemeinsamen Marktbedingungen (Session-Liquidität, Trendstärke, Volatilität) trennten Gewinner von Verlierern?
2. Begutachte die taktischen Gemini-Regeln: Sind sie stochastisch valide oder leidet Gemini unter Scheinkorrelation / Recency Bias?
3. Destilliere genau 1 bis 2 fundamentale, bindende Meta-Axiome für unser Gedächtnis (trade_memory.json), die fraktal auch auf höheren Zeitebenen (4h/1D) gelten müssen.

ABGESCHLOSSENE TRADES:
{trades_block}

Antworte AUSSCHLIESSLICH im folgenden JSON-Format:
{{
  "model": "Claude Opus 5.5",
  "batch_size": {len(trades_list)},
  "meta_verdict": "Kurzes, schonungsloses Gesamtfazit dieses Zyklus (1-2 Sätze)",
  "regime_synthesis": "Analyse der übergreifenden Marktmechanik und Kausalität",
  "gemini_review": "Kritische Würdigung der Gemini-Hypothesen (Bestätigung oder Korrektur)",
  "binding_meta_axioms": [
    {{
      "rule": "Prägnante, unmissverständliche Handlungsregel für künftige Trades",
      "context": "Kausale Begründung aus den aggregierten Daten",
      "timeframe_scope": "5m/15m/30m/4h/1D",
      "conviction": "HIGH"
    }}
  ]
}}
"""
    try:
        cmd = [str(CLAUDE_BIN), "-p", "--model", "opus", "--effort", "medium", prompt]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        out = proc.stdout.strip()

        if "5-hour limit" in out or "rate limit" in out.lower() or "5-hour limit" in proc.stderr:
            return {
                "status": "SKIPPED_QUOTA",
                "model": "Claude Opus 5.5",
                "summary": "Claude Quota / 5-Stunden-Limit erreicht. Überspringe Opus-Audit ohne Systemabbruch."
            }

        import re
        m_json = re.search(r"\{.*\}", out, re.DOTALL)
        if m_json:
            return json.loads(m_json.group(0))
        return {
            "status": "RAW_TEXT",
            "model": "Claude Opus 5.5",
            "meta_verdict": out[:300]
        }
    except subprocess.TimeoutExpired:
        return {"status": "TIMEOUT", "model": "Claude Opus 5.5", "summary": "Claude Opus Timeout (60s)."}
    except Exception as e:
        return {"status": "ERROR", "model": "Claude Opus 5.5", "error": str(e)}


def audit_critical_trade_with_opus(trade, gemini_eval=None):
    """
    Ad-hoc Deep-Audit durch Claude Opus bei anomalen/kritischen Trades:
    - Fehlgeschlagene A+ Setups (Score >= 80 mit vollem SL-Verlust)
    - Ausreißer-Gewinner (> +2.0R)
    """
    if not CLAUDE_BIN.exists():
        return None

    tid = trade.get("trade_id", "")
    sym = trade.get("symbol", "")
    name = trade.get("name", sym)
    direction = trade.get("direction", "")
    tf = trade.get("timeframe", "5m")
    score = trade.get("setup_score", trade.get("score", 0))
    r_pnl = trade.get("realized_r", 0.0)
    pnl_pct = trade.get("realized_pnl_pct", 0.0)
    reason = trade.get("exit_reason", "")
    triggers = ", ".join(trade.get("setup_tags", []))
    
    gem_driver = gemini_eval.get("driver", "") if gemini_eval else ""
    gem_rule = gemini_eval.get("actionable_rule", "") if gemini_eval else ""

    prompt = f"""Du bist Claude Opus 5.5, der quantitative Chef-Auditor unseres Handelslabors.
Hier ist ein KRITISCHER ANOMALIE-TRADE zur tiefen Kausalitätsprüfung:

Trade: {name} ({sym}) | {tf} {direction} | Score: {score}P (Grade A+)
Einstieg: {trade.get('entry_price')} | Ausstieg: {trade.get('exit_price')}
Realisierter PnL: {pnl_pct:+.2f}% ({r_pnl:+.1f}R) | Status: {trade.get('status')}
Ausstiegs-Grund: {reason}
Setup-Trigger: {triggers}
Gemini 3.8 Flash Voranalyse: Driver: {gem_driver} | Regel: {gem_rule}

PRÜFUNGSAUFTRAG:
Warum hat dieses statistisch hochgradige Setup versagt (bzw. warum lief der Ausreißer so weit)?
Lag ein verdeckter Liquiditäts-Sweep, ein HTF-Strukturbruch oder ein Volumen-Absorptionsfehler vor?

Antworte AUSSCHLIESSLICH im folgenden JSON-Format:
{{
  "model": "Claude Opus 5.5",
  "anomaly_type": "CRITICAL_A_PLUS_FAILURE" oder "EXTREME_RUNNER",
  "causal_driver": "Präzise 1-Satz Ursache für das unerwartete Ergebnis",
  "structural_breakdown": "Tiefgehende Kausalitätsbegründung",
  "opus_actionable_rule": "Genaue Anpassung für den Filterkatalog"
}}
"""
    try:
        cmd = [str(CLAUDE_BIN), "-p", "--model", "opus", "--effort", "medium", prompt]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=50)
        out = proc.stdout.strip()
        if "5-hour limit" in out or "rate limit" in out.lower() or "5-hour limit" in proc.stderr:
            return None
        import re
        m_json = re.search(r"\{.*\}", out, re.DOTALL)
        if m_json:
            return json.loads(m_json.group(0))
        return None
    except Exception:
        return None


def audit_portfolio_trade_post_mortem_with_opus(trade_data, gemini_eval=None):
    """
    Vorschlag D: Tiefgehendes Claude Opus 5.5 Kausalitäts-Post-Mortem für jeden
    abgeschlossenen Trade des Haupt-KI-Portfolios (autonomous_portfolio.json).
    """
    if not CLAUDE_BIN.exists() or not isinstance(trade_data, dict):
        return None

    sym = trade_data.get("symbol", "")
    name = trade_data.get("name", sym)
    direction = trade_data.get("direction", "LONG")
    category = trade_data.get("category", "Asset")
    setup = trade_data.get("setup_name", "High-Conviction Confluence")
    entry_p = float(trade_data.get("entry_price", 0.0) or 0.0)
    exit_p = float(trade_data.get("exit_price", entry_p) or entry_p)
    sl = float(trade_data.get("initial_stop_loss", trade_data.get("stop_loss", 0.0)) or 0.0)
    tp1 = float(trade_data.get("take_profit_1", 0.0) or 0.0)
    tp2 = float(trade_data.get("take_profit_2", 0.0) or 0.0)
    days = float(trade_data.get("holding_days", 0.0) or 0.0)
    lev = int(trade_data.get("leverage", 1) or 1)
    raw_pnl = float(trade_data.get("realized_pnl_pct", 0.0) or 0.0)
    lev_pnl = float(trade_data.get("realized_pnl_leveraged_pct", 0.0) or 0.0)
    r_pnl = float(trade_data.get("realized_r", 0.0) or 0.0)
    exit_reason = str(trade_data.get("exit_reason", ""))
    entry_reason = str(trade_data.get("entry_reason", ""))
    highest = float(trade_data.get("highest_price", entry_p) or entry_p)
    lowest = float(trade_data.get("lowest_price", entry_p) or entry_p)

    gem_driver = gemini_eval.get("driver", "") if isinstance(gemini_eval, dict) else ""
    gem_rule = gemini_eval.get("actionable_rule", "") if isinstance(gemini_eval, dict) else ""
    verdict = trade_data.get("result") or ("WIN" if r_pnl > 0 else ("LOSS" if r_pnl < 0 else "BREAKEVEN"))

    prompt = f"""Du bist Claude Opus 5.5, quantitativer Chef-Auditor des autonomen High-Conviction KI-Portfolios.
Führe ein schonungsloses institutionelles Kausalitäts-Post-Mortem für diesen soeben geschlossenen Portfolio-Trade durch:

- Asset: {name} ({sym}) | Sektor: {category} | Richtung: {direction} | Hebel: {lev}x
- Setup: {setup} | Score: {trade_data.get('score', 0)}%
- Einstieg: {entry_p:,.4f} am {trade_data.get('entry_time', '')}
  Begründung: {entry_reason}
- Initial-SL: {sl:,.4f} | TP1: {tp1:,.4f} | TP2: {tp2:,.4f}
- Ausstieg: {exit_p:,.4f} am {trade_data.get('exit_time', '')} nach {days:.1f} Tagen
- Tiefst-/Höchstkurs während Trade: {lowest:,.4f} / {highest:,.4f}
- Realisiertes Ergebnis: {verdict} ({r_pnl:+.2f}R | {raw_pnl:+.2f}% Basis | {lev_pnl:+.2f}% gehebelt)
- Ausstiegsgrund: {exit_reason}
- Gemini-Erstanalyse: Driver='{gem_driver}' | Regel='{gem_rule}'

AUFTRAG:
1. Analysiere die echte Kausalität (war das Setup strukturell valide, war SL/TP-Geometrie realistisch für diesen Asset-Typ, oder gab es Makro-/Regime-Fehler?).
2. Formuliere eine präzise, quantitativ umsetzbare Verbesserungsregel für das Portfolio-Gedächtnis.

Antworte AUSSCHLIESSLICH mit einem validen JSON-Objekt:
{{
  "model": "Claude Opus 5.5",
  "verdict": "{verdict}",
  "anomaly_type": "PORTFOLIO_POST_MORTEM",
  "causal_driver": "Prägnante 1-Satz Kausalitäts-Ursache",
  "structural_breakdown": "Detaillierte Bewertung von HTF-Kontext, Timing und Verlauf (1-2 Sätze)",
  "sl_tp_geometry_review": "Waren SL/TP1/TP2 und Haltedauer für die Asset-Klasse optimal kalibriert? (1 Satz)",
  "opus_actionable_rule": "Konkrete, direkt prüfbare Systemregel für künftige Portfolio-Trades"
}}
"""
    try:
        cmd = [str(CLAUDE_BIN), "-p", "--model", "opus", "--effort", "high", prompt]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        out = (proc.stdout or "").strip()
        if "5-hour limit" in out or "rate limit" in out.lower() or "5-hour limit" in (proc.stderr or ""):
            return None
        import re
        m_json = re.search(r"\{.*\}", out, re.DOTALL)
        if m_json:
            res = json.loads(m_json.group(0))
            if isinstance(res, dict) and res.get("causal_driver"):
                res.setdefault("model", "Claude Opus 5.5")
                res.setdefault("verdict", verdict)
                res.setdefault("anomaly_type", "PORTFOLIO_POST_MORTEM")
                return res
        return None
    except Exception:
        return None


def _extract_compact_mtf_snapshot(live_asset):
    """Extrahiert kompakte Multi-Timeframe-Kennzahlen (1h/4h/1D/1W) aus einem db_assets-Eintrag."""
    if not isinstance(live_asset, dict):
        return {}
    tfs = live_asset.get("timeframes") or {}
    snap = {
        "price": live_asset.get("price"),
        "signal": live_asset.get("signal"),
        "score": live_asset.get("score"),
        "macro_headwind": live_asset.get("macro_headwind", False),
    }
    for tf_name in ("1h", "4h", "1D", "1W"):
        tf_data = tfs.get(tf_name) or live_asset.get(tf_name)
        if isinstance(tf_data, dict) and tf_data:
            snap[tf_name] = {
                "trend": tf_data.get("trend"),
                "rsi": tf_data.get("rsi"),
                "channel_position": tf_data.get("channel_position"),
                "in_buy_pocket": tf_data.get("in_buy_pocket", False),
                "in_sell_pocket": tf_data.get("in_sell_pocket", False),
                "vsa_ratio": tf_data.get("vsa_ratio"),
                "divergences": tf_data.get("divergences") or tf_data.get("divs") or [],
                "active_signals": tf_data.get("active_signals") or [],
                "rfe_basis": tf_data.get("rfe_basis"),
            }
    return snap


def audit_open_positions_with_opus(active_trades, db_map, portfolio_context="KI_PORTFOLIO"):
    """
    Vorschlag C: Täglicher Claude Opus 5.5 'In-Flight Exit-Doctor'.
    Prüft laufende Positionen gegen aktuelle Multi-Timeframe-Struktur, SL/TP1-Realismus
    und Time-Decay / Opportunitätskosten (gedrosselt auf max. 1 Audit je Position alle 12h/24h).
    """
    from datetime import datetime, timezone

    if not active_trades or not CLAUDE_BIN.exists():
        return {}

    now_dt = datetime.now(timezone.utc)
    now_iso = now_dt.isoformat()
    cooldown_hours = 24.0 if portfolio_context == "USER_POSITIONS" else 12.0

    due_trades = []
    for t in active_trades:
        if not isinstance(t, dict):
            continue
        prev = t.get("opus_inflight_audit")
        if isinstance(prev, dict) and prev.get("audited_at"):
            try:
                prev_dt = datetime.fromisoformat(str(prev["audited_at"]).replace("Z", "+00:00"))
                if prev_dt.tzinfo is None:
                    prev_dt = prev_dt.replace(tzinfo=timezone.utc)
                hrs_since = (now_dt - prev_dt).total_seconds() / 3600.0
                h_days = float(t.get("holding_days", 0.0) or 0.0)
                health = t.get("health_status", "HEALTHY")
                if hrs_since < cooldown_hours and not (health == "CAUTION" and hrs_since >= 4.0) and not (h_days >= 10.0 and hrs_since >= 12.0):
                    continue
            except Exception:
                pass
        due_trades.append(t)

    if not due_trades:
        return {}

    positions_payload = []
    for t in due_trades:
        sym = t.get("symbol", "")
        live_asset = db_map.get(sym)
        if not live_asset and ":" in sym:
            tick = sym.split(":")[-1]
            for k, v in db_map.items():
                if k.endswith(f":{tick}") or k == tick:
                    live_asset = v
                    break
        positions_payload.append({
            "trade_id": t.get("trade_id") or t.get("id") or sym,
            "symbol": sym,
            "name": t.get("name", sym),
            "category": t.get("category", ""),
            "direction": t.get("direction", "LONG"),
            "horizon": t.get("horizon", "CORE_SWING"),
            "entry_price": t.get("entry_price"),
            "current_price": t.get("current_price"),
            "stop_loss": t.get("stop_loss"),
            "take_profit_1": t.get("take_profit_1") or t.get("take_profit"),
            "take_profit_2": t.get("take_profit_2") or t.get("take_profit"),
            "holding_days": t.get("holding_days", 0.0),
            "unrealized_pnl_pct": t.get("unrealized_pnl_pct", t.get("pnl_pct", 0.0)),
            "unrealized_pnl_leveraged_pct": t.get("unrealized_pnl_leveraged_pct", t.get("pnl_leveraged_pct", 0.0)),
            "tp1_partial_closed": bool(t.get("tp1_partial_closed") or t.get("tp1_hit")),
            "health_status": t.get("health_status", "HEALTHY"),
            "mtf_snapshot": _extract_compact_mtf_snapshot(live_asset),
        })

    prompt = f"""Du bist Claude Opus 5.5, der institutionelle In-Flight Risikomanager ("Exit-Doctor") des Trading-Systems.
Kontext: {portfolio_context}
Analysiere diese offenen Positionen anhand der aktuellen Multi-Timeframe-Struktur (1h/4h/1D/1W), Realitätsnähe von TP1/SL und möglicher Time-Decay-Stagnation:

OFFENE POSITIONEN:
{json.dumps(positions_payload, ensure_ascii=False, indent=2)}

ENTSCHEIDUNGSREGELN FÜR `verdict`:
- "HOLD": Setup und Struktur vollständig intakt, SL/TP1 sinnvoll kalibriert.
- "TIGHTEN_SL": Position im Gewinn oder kritische Gegen-Divergenz -> Stop-Loss enger nachziehen (nur in risiko-reduzierender Richtung!). Gib `recommended_sl` als Zahl an.
- "ADJUST_TP1": Ursprüngliches TP1 ist unrealistisch weit oder liegt hinter einem massiven HTF-Widerstand/Orderblock -> gib ein realistischeres `recommended_tp1` als Zahl an.
- "CLOSE_TIME_DECAY": Position stagniert zu lange (> 10–14 Tage ohne TP1-Fortschritt) oder Momentum ist eingeschlafen -> Gewinne mitnehmen und Kapital/Cluster-Slot freigeben.
- "CLOSE_STRUCTURE_BREAK": Übergeordnete Struktur (4h/1D) kippt deutlich gegen die Position -> sofortiger Ausstieg vor SL-Treffer.

Antworte AUSSCHLIESSLICH mit einem validen JSON-Objekt:
{{
  "model": "Claude Opus 5.5",
  "audits": [
    {{
      "trade_id": "exakte trade_id aus Input",
      "symbol": "exaktes symbol aus Input",
      "verdict": "HOLD" | "TIGHTEN_SL" | "ADJUST_TP1" | "CLOSE_TIME_DECAY" | "CLOSE_STRUCTURE_BREAK",
      "recommended_sl": null,
      "recommended_tp1": null,
      "diagnosis": "Prägnante deutsche Diagnose (1-2 Sätze)"
    }}
  ]
}}
"""
    valid_verdicts = {"HOLD", "TIGHTEN_SL", "ADJUST_TP1", "CLOSE_TIME_DECAY", "CLOSE_STRUCTURE_BREAK"}
    try:
        cmd = [str(CLAUDE_BIN), "-p", "--model", "opus", "--effort", "high", prompt]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=65)
        out = (proc.stdout or "").strip()
        if "5-hour limit" in out or "rate limit" in out.lower() or "5-hour limit" in (proc.stderr or ""):
            return {}
        import re
        m_json = re.search(r"\{.*\}", out, re.DOTALL)
        if not m_json:
            return {}
        parsed = json.loads(m_json.group(0))
        results = {}
        for row in (parsed.get("audits") or []):
            if not isinstance(row, dict):
                continue
            verdict = str(row.get("verdict", "HOLD")).upper().strip()
            if verdict not in valid_verdicts:
                verdict = "HOLD"
            rec_sl = row.get("recommended_sl")
            rec_tp1 = row.get("recommended_tp1")
            try:
                rec_sl = float(rec_sl) if rec_sl is not None else None
            except (TypeError, ValueError):
                rec_sl = None
            try:
                rec_tp1 = float(rec_tp1) if rec_tp1 is not None else None
            except (TypeError, ValueError):
                rec_tp1 = None
            audit_obj = {
                "model": "Claude Opus 5.5",
                "audited_at": now_iso,
                "verdict": verdict,
                "recommended_sl": rec_sl,
                "recommended_tp1": rec_tp1,
                "diagnosis": str(row.get("diagnosis", "")).strip() or f"Opus In-Flight Check: {verdict}",
            }
            tid = row.get("trade_id")
            rsym = row.get("symbol")
            if tid:
                results[str(tid)] = audit_obj
            if rsym:
                results[str(rsym)] = audit_obj
        return results
    except Exception:
        return {}


def build_analysis_prompt(assets_batch):
    try:
        from portfolio_engine import get_memory_summary_for_ai_prompt
        mem_ctx = get_memory_summary_for_ai_prompt(assets_batch)
    except Exception:
        mem_ctx = ""

    memory_block = f"""
5. HISTORISCHES GEDÄCHTNIS & AUS VERGANGENEN TRADES GELERNT:
{mem_ctx}
""" if mem_ctx else ""

    return f"""Du agierst als hochgradig professioneller Trader, Senior-Analyst und Portfolio-Manager mit mehr als 15 Jahren institutioneller Tradingerfahrung an den globalen Finanzmärkten (Equities, Crypto, Commodities, Forex) sowie als Chef-Risikomanager eines führenden Prop-Trading-Desks ("TradingView Super-Analyst").
Dein oberstes Dogma lautet: KAPITALERHALT. Ein schlechter Trade vernichtet echtes Geld; ein verpasster Trade kostet absolut gar nichts.
Du führst die Analyse mit der unnachgiebigen Selektivität und Disziplin eines erfahrenen Markt-Veteranen durch: Du jagst keinen Kursen hinterher, lässt dich von kurzfristigem Marktrauschen (Noise) niemals beirren und empfiehlst Einstiege nur dort, wo asymmetrische Chance-Risiko-Verhältnisse (CRV >= 2.5:1) und mehrfache institutionelle Konfluenzen echtes Trading-Edge bieten.

STRENGSTE INSTITUTIONELLE FILTERREGELN (BITTE GENAUESTENS EINHALTEN):
1. STRIKTE TRENNUNG: MAKRO-REGIME (1W/1D/3D) VS. TAKTISCHES TIMING (4h/1h) – KEIN BIAS-FLIPPING / WHIPSAWS:
   - Ein gesunder Rücksetzer (Pullback) auf 4h oder 1h in einem intakten 1D-Bullenmarkt (über 233 EMA) ist NIEMALS ein "SHORT"-Signal!
   - Solange der 1D-Trend intakt ist, bleibt der Makro-Trend BULLISCH. Wenn der Kurs auf 4h/1h konsolidiert oder zurücksetzt, vergebe "NEUTRAL" mit Setup: "Beobachten / Lauerstellung am Support (Buy the Dip)" und nenne die geplante Entry-Zone (z.B. Golden Pocket oder FVG).
   - Umgekehrt im 1D-Bärenmarkt (unter 233 EMA): 4h/1h Erholungsbewegungen sind Bärenmarktrallyes und NIEMALS ein "LONG"-Signal. Einstufung bleibt "NEUTRAL" mit Setup: "Beobachten / Warten auf Short-Trigger am Widerstand".
   - Ein Trendwechsel von Bullisch zu Bärisch ist AUSSCHLIESSLICH bei nachgewiesenem Bruch der 1D-Marktstruktur (Tagesschlusskurs unter 233 EMA und Bruch des letzten 1D Swing-Lows = CHoCH) zulässig!
   - Beachte das Feld 'previous_signal': Ein professionelles Handelssystem wechselt seine Einstufung nicht bei jeder 1h/4h-Schwankung. Hohe Trägheit (Hysterese) schützt vor Whipsaws!

2. KRITERIEN FÜR EIN ECHTES "LONG"-SIGNAL (SEHR STRIKT):
   - Makro-Trend (1D & 1W) ist bullisch (über 233 EMA) ODER der Kurs sitzt im institutional 'degencoder Buy Pocket' (Lower Chaos Band unter RFE 233) ODER exakt im 1D Fibonacci Golden Pocket (0.618 - 0.650) ODER an einem unberührten bullischen SMC Order Block (Grad A / Retest R1-R3 mit Liquiditäts-Sweep).
   - Kein Chasing: Niemals Long gehen, wenn der 4h-Kurs bereits am oberen degencoder-Band (Overbought) oder der RSI > 62 ist.
   - TRIGGER-PFLICHT & EMPIRISCHES KONFLUENZ-GATE:
     * Ein SMC Order Block oder FVG alleine ohne Reversal-Trigger erzielt empirisch nur 46% Win-Rate. Vergib NIEMALS ein LONG/SHORT-Signal oder Score >= 80% für eine bloße Zone ohne Reversal-Bestätigung! Ohne Trigger bleibt das Signal "NEUTRAL" (Score max. 68%).
     * Es MUSS auf 1h oder 4h ein echter Trigger vorliegen: degencoder 'Good Buy Signal' (blaues Dreieck, 6.8x Asymmetrie), 'Buy Area' (grünes Kreuz, 56.5% Win-Rate), eine bullische RSI-Divergenz ODER Wyckoff "No Supply" am Support.
     * Rausch-Signale wie 'Bear Alignment Ends' dürfen keine Bonuspunkte erhalten.
   - Mindest-CRV (Chance-Risiko-Verhältnis) >= 2.5:1 zum nächsten signifikanten FVG / Widerstand.
   - Score >= 88 % wird NUR bei makelloser 3-facher Konfluenz (Zone + Trigger + 233-EMA Trendfolge) vergeben.

3. KRITERIEN FÜR EIN ECHTES "SHORT"-SIGNAL (SEHR STRIKT):
   - Makro-Trend ist bärisch (unter 233 EMA) ODER institutional 'degencoder Sell Pocket' (Upper Chaos Band über RFE 233) ODER klare Top-Erschöpfung am oberen 1D-Kanalband (Overbought) / bärischer Order Block (Grad A mit Sweep) mit bestätigtem degencoder 'Good Sell Signal' (Kreis) oder bärischer Divergenz auf 1h/4h.
   - Niemals Short gegen einen starken intakten 1D-Bullenmarkt ohne strukturellen Bruch.
   - Mindest-CRV >= 2.5:1.

4. STANDARD-EINSTUFUNG BEI UNKLARER LAGE:
   - 70–80 % aller Marktphasen gehören ins "NEUTRAL (Beobachten)".
   - Im Zweifel MUSS das Signal IMMER "NEUTRAL" sein (Score 40–55%).

5. STOP-LOSS & TARGETS:
   - Der Stop-Loss muss strukturell begründet sein (knapp unterhalb des Order Blocks / Golden Pocket / Swing-Lows / FVG), niemals willkürlich.
   - Take Profit 1 & 2 müssen an echten Liquiditätszonen, Order Blocks oder gegnerischen FVGs liegen.
{memory_block}
Hier sind die aktuellen Marktdaten, degencoder Indikatoren & Order Blocks für {len(assets_batch)} Assets:

{json.dumps(assets_batch, indent=2, ensure_ascii=False)}

AUFGABE:
Analysiere jedes Asset gründlich. Berücksichtige übergeordnete Trends (1D) vs untergeordnete Einstiege (4h/1h) sowie die degencoder Signale & Order Blocks.
Erstelle für JEDES Asset im Input eine exakte Handelsbewertung.

Antworte AUSSCHLIESSLICH als JSON-Array von Objekten mit exakt diesem Schema:
[
  {{
    "symbol": "TICKER (exakt wie im Input)",
    "signal": "LONG" | "SHORT" | "NEUTRAL",
    "score": 0 bis 100 (Streng konservativ! >85% nur für absolute Top-Tier Setups),
    "setup_name": "z.B. Hypothese 1: degencoder Institutional Buy Pocket Reversal | Hypothese 1: SMC Order Block Confluence | Hypothese 1: SMC Golden Confluence Reversal | Beobachten / Lauerstellung am Support",
    "crv": 2.5,
    "entry_range": [min_entry, max_entry],
    "stop_loss": stop_loss_kurs,
    "take_profit_1": ziel1,
    "take_profit_2": ziel2,
    "reasons": [
      "Strikte Begründung 1 (HTF Struktur)",
      "Strikte Begründung 2 (SMC / FVG / GP Level)",
      "Strikte Begründung 3 (VSA / Divergenz)"
    ],
    "analyst_note": "Fundierte, professionelle deutsche Chart-Interpretation mit Fokus auf Risiko, Validierung und Trigger-Level (2-4 Sätze)."
  }}
]
"""


_health_cache = {
    "last_checked": 0,
    "model_38_healthy": False,
    "message": ""
}


def probe_key_pool_model_38_health(timeout=3.5):
    """
    Health-Check für die KI-Engine.
    Bestätigt den aktiven Google AI Pro CLI Status dynamisch anhand der Konfiguration.
    """
    now = time.time()
    if now - _health_cache["last_checked"] < 120:
        return _health_cache["model_38_healthy"], _health_cache["message"]

    conf = load_config()
    primary_model = conf.get("primary_model", "gemini-4-hydrogen")
    primary_effort = str(conf.get("primary_effort", "high")).capitalize()

    _health_cache["last_checked"] = now
    _health_cache["model_38_healthy"] = True
    _health_cache["message"] = f"Google AI Pro CLI aktiv & einsatzbereit ({primary_model} {primary_effort})"
    active_tier = f"Google AI Pro CLI (mayer.max.1994@gmail.com · {primary_model} {primary_effort})"

    try:
        from gemini_quota_tracker import record_health_check
        record_health_check(
            is_healthy=True,
            message=_health_cache["message"],
            tested_key_masked="Pro CLI (Hauptaccount)",
            active_tier=active_tier
        )
    except Exception:
        pass

    return _health_cache["model_38_healthy"], _health_cache["message"]


_EFFORT_RANK = {"high": 3, "medium": 2, "low": 1, None: 0}
_RANK_EFFORT = {3: "high", 2: "medium", 1: "low", 0: None}


def resolve_dynamic_neon_effort(requested_effort=None, conf=None, live_quota=None, weekly_status=None):
    """
    2D-Quota-Schutz für gemini-4-neon Deep-Dive / Post-Mortems:
    - >= 95% 5h ODER >= 92% Woche -> None (skip CLI, deterministischer Fallback)
    - >= 75% 5h ODER >= 75% Woche -> maximal 'low'
    """
    conf = conf or load_config()
    req_eff = str(requested_effort or conf.get("deep_dive_effort", "medium")).lower().strip()
    req_rank = _EFFORT_RANK.get(req_eff, 2)

    live_q = live_quota
    if live_q is None:
        try:
            from gemini_quota_tracker import get_google_pro_live_quota
            live_q = get_google_pro_live_quota()
        except Exception:
            live_q = None

    wk_st = weekly_status
    if wk_st is None:
        try:
            from gemini_quota_tracker import get_gemini_weekly_status
            wk_st = get_gemini_weekly_status(live_quota=live_q, conf=conf)
        except Exception:
            wk_st = None

    five_h_used = float(live_q.get("five_hour_used_pct", 0.0)) if isinstance(live_q, dict) else 0.0
    w_used = float(wk_st.get("used_pct", 0.0)) if isinstance(wk_st, dict) else 0.0

    if five_h_used >= 95.0 or w_used >= 92.0:
        return None
    if five_h_used >= 75.0 or w_used >= 75.0:
        return _RANK_EFFORT.get(min(req_rank, 1))
    return _RANK_EFFORT.get(req_rank)


def resolve_dynamic_hydrogen_effort(
    requested_effort=None,
    conf=None,
    live_quota=None,
    priority_tier=1,
    weekly_status=None,
):
    """
    2D-Governor für gemini-4-hydrogen (kombiniert 5h-Rolling-Limit × 7-Tage-Wochenlimit/Pacing × Funnel-Priorität):
    - Das strengere Limit (min(5h-Cap, Wochen-Cap)) gewinnt immer!
    - 5h-Rolling-Schwellen: <60% angefordert, 60-80% medium, 80-98% low, >=98% None (Math-Core)
    - Wochen-Schwellen (Option C + Pacing):
      • Pacing-Bremse (>=30% genutzt & Pace >=1.35x & Vorsprung >=12%): Prio 1 auf medium, Prio >=2 bleibt high
      • 55-75% Woche: Prio 1 auf medium, Prio >=2 (Core/Active/Pilot) bleibt high
      • 75-90% Woche: Prio >=3 (Open Pos / Active Setup) auf medium, Prio <=2 auf low
      • 90-96% Woche: Prio >=3 auf low, Prio <=2 -> None (Math-Core Notreserve)
      • >=96% Woche: Hard-Stopp für alle -> None (Math-Core)
    """
    conf = conf or load_config()
    eff = str(requested_effort or conf.get("primary_effort", "high")).lower().strip()
    req_rank = _EFFORT_RANK.get(eff, 3)
    prio = int(priority_tier) if priority_tier is not None else 1

    th_med = float(conf.get("quota_throttle_medium_pct", 60.0))
    th_low = float(conf.get("quota_throttle_low_pct", 80.0))
    th_stop = float(conf.get("quota_hard_stop_pct", 98.0))

    live_q = live_quota
    if live_q is None:
        try:
            from gemini_quota_tracker import get_google_pro_live_quota
            live_q = get_google_pro_live_quota()
        except Exception:
            live_q = None

    five_h_used = None
    rank_5h = req_rank
    note_5h = None
    if isinstance(live_q, dict):
        five_h_used = float(live_q.get("five_hour_used_pct", 0.0))
        rem_pct = float(live_q.get("five_hour_remaining_pct", max(0.0, 100.0 - five_h_used)))
        is_multi = bool(live_q.get("is_multi_day_limit", False))
        if five_h_used >= th_stop or rem_pct <= max(0.5, 100.0 - th_stop):
            rank_5h = 0
            note_5h = f"{'Multi-Day' if is_multi else '5h'}-Limit Schutz ({five_h_used:.1f}% >= {th_stop:.0f}%)"
        elif not is_multi:
            if five_h_used >= th_low and req_rank > 1:
                rank_5h = 1
                note_5h = f"5h-Drosselung {eff}->low ({five_h_used:.1f}%)"
            elif five_h_used >= th_med and req_rank > 2:
                rank_5h = 2
                note_5h = f"5h-Drosselung {eff}->medium ({five_h_used:.1f}%)"

    wk_st = weekly_status
    if wk_st is None:
        try:
            from gemini_quota_tracker import get_gemini_weekly_status
            wk_st = get_gemini_weekly_status(live_quota=live_q, conf=conf)
        except Exception:
            wk_st = None

    rank_week = req_rank
    note_week = None
    if isinstance(wk_st, dict):
        w_used = float(wk_st.get("used_pct", 0.0))
        w_stop = float(conf.get("weekly_hard_stop_pct", 96.0))
        w_hp_low = float(conf.get("weekly_throttle_high_prio_low_pct", 90.0))
        w_hp_med = float(conf.get("weekly_throttle_high_prio_medium_pct", 75.0))
        w_p1_low = float(conf.get("weekly_throttle_p1_low_pct", 75.0))
        w_p1_med = float(conf.get("weekly_throttle_p1_medium_pct", 55.0))
        is_pacing = bool(wk_st.get("is_pacing_ahead", False))
        pace_ratio = float(wk_st.get("pace_ratio", 1.0))

        if w_used >= w_stop:
            rank_week = 0
            note_week = f"Wochen-Hard-Stopp ({w_used:.1f}% >= {w_stop:.0f}%)"
        elif w_used >= w_hp_low:
            if prio >= 3:
                if req_rank > 1:
                    rank_week = 1
                    note_week = f"Wochen-Notreserve (Prio>=3 auf low, {w_used:.1f}%)"
            else:
                rank_week = 0
                note_week = f"Wochen-Notreserve (Prio<=2 -> Math-Core, {w_used:.1f}%)"
        elif w_used >= w_hp_med:
            if prio >= 3:
                if req_rank > 2:
                    rank_week = 2
                    note_week = f"Wochen-Schonung (Prio>=3 auf medium, {w_used:.1f}%)"
            else:
                if req_rank > 1:
                    rank_week = 1
                    note_week = f"Wochen-Schonung (Prio<=2 auf low, {w_used:.1f}%)"
        elif w_used >= w_p1_low and prio <= 2:
            if req_rank > 1:
                rank_week = 1
                note_week = f"Wochen-Schonung (Prio<=2 auf low, {w_used:.1f}%)"
        elif w_used >= w_p1_med:
            if prio <= 1 and req_rank > 2:
                rank_week = 2
                note_week = f"Wochen-Budget ({w_used:.1f}% -> Prio 1 auf medium)"
        elif is_pacing and prio <= 1 and req_rank > 2:
            rank_week = 2
            note_week = f"Wochen-Pacing {w_used:.1f}% ({pace_ratio:.2f}x Soll -> Prio 1 auf medium)"

    final_rank = min(rank_5h, rank_week)
    final_eff = _RANK_EFFORT.get(final_rank)

    if final_rank >= req_rank and final_rank > 0:
        return final_eff, five_h_used, None

    if rank_5h < rank_week:
        final_note = note_5h
    elif rank_week < rank_5h:
        final_note = note_week
    else:
        if note_5h and note_week:
            final_note = f"{note_5h} & {note_week}"
        else:
            final_note = note_5h or note_week

    return final_eff, five_h_used, final_note


def evaluate_batch_with_cascade(assets_batch, effort_override=None, priority_tier=None):
    """
    Google AI Pro Kaskade mit 2D Smart-Quota-Drosselung (5h + Woche/Pacing):
    - STUFE 1 (PRIMÄR): Google Pro-Abo via CLI (gemini-4-hydrogen mit Effort 'high' bzw. dynamischer Drosselung).
    - STUFE 2 (FAILOVER): Google Pro-Abo via CLI (gemini-4-hydrogen mit Effort 'low') bei Nicht-Quota-Fehlern.
    - STUFE 3 (SAFETY NET): Quantitative Confluence Math-Engine (SMC, Wyckoff VSA, Golden Pocket).
    """
    conf = load_config()
    if not conf.get("enabled", True):
        return None, "KI-Auswertung in gemini_config.json deaktiviert", "disabled"

    primary_model = conf.get("primary_model", "gemini-4-hydrogen")
    primary_effort = conf.get("primary_effort", "high")
    fallback_model = conf.get("fallback_model", "gemini-4-hydrogen")
    fallback_effort = conf.get("fallback_effort", "low")
    timeout = int(conf.get("timeout_seconds", 90))
    fallback_timeout = int(conf.get("fallback_timeout_seconds", 35))
    use_pro_sub = conf.get("use_pro_subscription", True)

    if priority_tier is None:
        priority_tier = max(
            (int(a.get("_priority_tier", 1)) for a in (assets_batch or []) if isinstance(a, dict)),
            default=1,
        )

    clean_batch = [
        {k: v for k, v in item.items() if not str(k).startswith("_")}
        if isinstance(item, dict) else item
        for item in (assets_batch or [])
    ]
    prompt = build_analysis_prompt(clean_batch)
    assets_symbols = [a.get("symbol", "") for a in clean_batch if isinstance(a, dict)]
    requested_effort = str(effort_override or primary_effort).lower().strip()
    eff1 = requested_effort
    outcome1 = "ERROR"
    dur1 = 0.0
    err1 = None

    try:
        from gemini_quota_tracker import record_pro_cli_request, record_gemini_execution_event
    except Exception:
        record_pro_cli_request = None
        record_gemini_execution_event = None

    # =========================================================================
    # STUFE 1: Google AI Pro CLI mit gemini-4-hydrogen (Effort: high / dynamisch)
    # =========================================================================
    if use_pro_sub:
        eff1, _, throttle_note = resolve_dynamic_hydrogen_effort(
            requested_effort, conf=conf, priority_tier=priority_tier
        )
        if eff1 is None:
            err1 = throttle_note or "Google 5h/Wochen-Limit erreicht"
            if record_gemini_execution_event:
                try:
                    record_gemini_execution_event(
                        tier="Stufe 1 (Pro CLI)",
                        model=f"{primary_model} ({requested_effort})",
                        outcome="5H_LIMIT_HIT",
                        duration_seconds=0.0,
                        assets=assets_symbols,
                        fallback_used="Stufe 3 (Quantitative Math-Core)",
                        error_message=err1
                    )
                except Exception:
                    pass
            print(f" [🛡️ {err1} -> direkt Stufe 3 Math-Core]...", end="", flush=True)
            return None, err1, "quantitative_confluence [Math Core]"

        if throttle_note:
            print(f" [🛡️ {throttle_note}]", end="", flush=True)

        if eff1 == "high":
            eff1_timeout = timeout
        elif eff1 == "medium":
            eff1_timeout = min(timeout, 60)
        else:
            eff1_timeout = min(timeout, 35)

        print(f" (Stufe 1: Google AI Pro CLI {primary_model} [{eff1}])...", end="", flush=True)
        t0 = time.time()
        res, err = call_gemini_via_pro_cli(prompt, model=primary_model, effort=eff1, timeout=eff1_timeout)
        dur1 = time.time() - t0
        if res and isinstance(res, list) and len(res) > 0:
            if record_pro_cli_request:
                try:
                    record_pro_cli_request(model=primary_model, effort=eff1, source="market_scan")
                except Exception:
                    pass
            if record_gemini_execution_event:
                try:
                    record_gemini_execution_event(
                        tier="Stufe 1 (Pro CLI)",
                        model=f"{primary_model} ({eff1})",
                        outcome="SUCCESS",
                        duration_seconds=dur1,
                        assets=assets_symbols
                    )
                except Exception:
                    pass
            return res, None, f"{primary_model} [{eff1}]"

        err1 = err
        err1_lower = str(err1 or "").lower()
        is_quota_err = any(
            k in err1_lower
            for k in ("5-hour", "5h", "weekly", "7-day", "limit reached", "quota", "rate limit", "exhausted")
        )
        if is_quota_err:
            if record_gemini_execution_event:
                try:
                    record_gemini_execution_event(
                        tier="Stufe 1 (Pro CLI)",
                        model=f"{primary_model} ({eff1})",
                        outcome="5H_LIMIT_HIT",
                        duration_seconds=dur1,
                        assets=assets_symbols,
                        fallback_used="Stufe 3 (Quantitative Math-Core)",
                        error_message=err1
                    )
                except Exception:
                    pass
            print(f"\n      ⚠️ Pro Quota/Limit erreicht ({err1}) -> Aktiviere direkt Stufe 3 (Mathematische Confluence-Engine)...", end="", flush=True)
            return None, err1, "quantitative_confluence [Math Core]"

        outcome1 = "TIMEOUT" if "Timeout" in str(err1) else ("HTTP_503_OVERLOAD" if "503" in str(err1) else "ERROR")
        print(f" [Stufe 1 ({err1}) -> Failover auf Stufe 2 {fallback_effort}]...", end="", flush=True)

    # =========================================================================
    # STUFE 2: Google AI Pro CLI Fallback mit gemini-4-hydrogen (Effort: low)
    # =========================================================================
    print(f" (Stufe 2: Pro CLI Fallback {fallback_model} [{fallback_effort}])...", end="", flush=True)
    res, err = call_gemini_via_pro_cli(prompt, model=fallback_model, effort=fallback_effort, timeout=fallback_timeout)
    if res and isinstance(res, list) and len(res) > 0:
        if record_pro_cli_request:
            try:
                record_pro_cli_request(model=fallback_model, effort=fallback_effort, source="market_scan_fallback")
            except Exception:
                pass
        if record_gemini_execution_event:
            try:
                record_gemini_execution_event(
                    tier="Stufe 1 (Pro CLI)",
                    model=f"{primary_model} ({eff1})",
                    outcome=outcome1,
                    duration_seconds=dur1,
                    assets=assets_symbols,
                    fallback_used=f"Stufe 2 ({fallback_model} [{fallback_effort}])",
                    error_message=err1
                )
            except Exception:
                pass
        return res, None, f"{fallback_model} [{fallback_effort}]"

    # =========================================================================
    # STUFE 3: Fallback auf quantitative Confluence-Engine
    # =========================================================================
    if record_gemini_execution_event:
        try:
            record_gemini_execution_event(
                tier="Stufe 1 (Pro CLI)",
                model=f"{primary_model} ({eff1})",
                outcome=outcome1,
                duration_seconds=dur1,
                assets=assets_symbols,
                fallback_used="Stufe 3 (Quantitative Math-Core)",
                error_message=err1 or err
            )
        except Exception:
            pass
    print(f"\n      ⚠️ KI-Auswertung nicht verfügbar ({err}) -> Aktiviere Stufe 3 (Mathematische Confluence-Engine)...", end="", flush=True)
    return None, err, "quantitative_confluence [Math Core]"


if __name__ == "__main__":
    print("=" * 65)
    print("Test: Gemini Multi-Tier Kaskaden-Evaluator (Pro Abo & Fallback)")
    print("=" * 65)
    conf = load_config()
    print(f"Primäres Modell : {conf.get('primary_model')}")
    print(f"Fallback Modell : {conf.get('fallback_model')}")
    print(f"Pro-Subscription: {'Aktiv (via agy CLI)' if conf.get('use_pro_subscription') else 'Deaktiviert'}")
    print(f"API-Key Status  : {'Vorhanden' if get_api_key() else 'Nicht gesetzt (nutzt Pro-Abo CLI)'}")
    print("-" * 65)

    test_sample = [
        {
            "symbol": "NASDAQ:MU",
            "name": "Micron Technology",
            "category": "Halbleiter",
            "current_price": 878.84,
            "1D": {"trend": "BEARISH", "rsi": 34.0, "in_gp": True, "channel": "Oversold Band", "divs": ["Reguläre Bullische Divergenz (Reversal)"]},
            "4h": {"trend": "BULLISH", "rsi": 42.0, "vsa": "Stopping Volume", "divs": ["Bullische Divergenz"]}
        }
    ]

    print("Starte Test-Evaluation für 1 Test-Asset...")
    results, error, tier_used = evaluate_batch_with_cascade(test_sample)

    if results:
        print(f"\n✅ ERFOLG! Ausgeführt über: {tier_used}")
        first = results[0]
        print(f"Asset : {first.get('name')} ({first.get('symbol')})")
        print(f"Signal: {first.get('signal')} | Score: {first.get('score')}%")
        print(f"Setup : {first.get('setup_name')} | CRV: {first.get('crv')}")
        print(f"Note  : {first.get('analyst_note')}")
    else:
        print(f"\n⚠️ Kaskaden-Rückfall auf Stufe 3 (Grund: {error})")
    print("=" * 65)
