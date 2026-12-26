"""In-process Communicate records. Clocks are offset ISO strings, days NY ISO dates.

Settings are book.selection() dicts. All payloads are JSON primitives. Returns,
sigmas, spreads, costs and contributions use log basis points. Probabilities 0..1.
Daily panel: {day:{symbol:{open,high,low,close,volume,available_at,source,
  optional rv_bps2, pre_bps, post_bps, iv_bps}}}; clean, point-in-time, sorted by day.
Minutes: {symbol:[{start,end,open,high,low,close,volume,available_at,source,
  optional vwap,spread_bps,slippage_bps,flow_evidence,cost_evidence}]}; closed 1-minute rows.
  Bare spreads/slippage can only be estimates. True OFI needs verified best-quote events.
Calendar: list from trading_clock.calendar_rows including future schedule only.
settings['symbol'] is the selected instrument. kwargs below are mandatory.

research.analyze(*, settings, at, target, calendar, panel, records, previous, policy=None, monitor=None)
    The optional monitor reads local, point-in-time rows for additional reviewed companies.
    The universe view lists sources and coverage gaps separately from the selected fit cohort.
    records: list of time-filtered source dicts. previous: previous analysis or None.
    Returns dict with news, trends, companies, observations, quality, events, score,
    rank, start. score = weighted total [1,5] or None. Events are current versions:
    {event_id, first_day, available_at, type, direction, intensity, credibility,
    surprise, symbols} where direction signed [-1,1], credibility [0,1].
    first_day is first affected market day. No labels.
daily.fit(*, settings, at, target, calendar, panel, research, labels, previous)
    labels: list of {event, symbol, day, k, on_bps, id_bps, volume_ratio, gap,
    available_at}, residuals market/sector stripped, gap bool. previous: baseline or None.
    Returns baseline dict including beta_market, beta_sector, version, gaps.
daily.prior(*, settings, at, target, calendar, panel, research, baseline, errors)
    errors: list of past signed intraday-day (actual minus mu_id) errors in bps.
    Returns card {mu_on, mu_id, sigma_day, shares, regime, q_sigma, beta_market,
    beta_sector, version, gaps, ...}. shares list of variance masses per settings slot.
    regime dict {trend,range,event}. Missing required inputs: valid dict with gaps
    and sigma_day None. Include sigma_on for overnight risk.
signal.features(*, settings, at, session, minutes, card)
    session: one calendar row. Returns raw factor record dict (incl. quality and gaps).
signal.train(*, settings, at, samples, previous, weekly, candidates, calendar, mode, receipts, observed)
    observed is the separately clocked raw feature stream, never a source of labels.
    samples chronological list of {day,slot,features,card,actual_bps,cost_bps,
    matured_at,prediction,execution}. Execution is optional. Stopped slots have no label.
    slot integer zero-based index of last finished slot. previous: model or None.
    candidates: list of proposed cards. Returns model dict including version, gaps,
    candidate decisions, regime fits, seasonal state. Keep last validated model.
signal.predict(*, settings, at, session, slot, features, card, model, event)
    Returns {mean_bps,sigma_bps,p_up,drift,gate,contributions,cost_bps,controls,
    gaps,...}, controls maps names zero,market,ofi to forecast bps or None.
    Ineligible: gaps and mean_bps None. No labels. Model frozen before session.
"""
