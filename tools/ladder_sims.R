# Stakes-ladder simulations (run via: python tools\ladder_sims.py, which writes the inputs first).
#
# 1,000 simulated futures per scenario. Each run starts at the bottom of the ladder, moves up when the bankroll
# covers the next stake and drops back when it falls under the current one. Results are checked at fixed volumes:
# tournaments at 1k / 5k / 10k entries, cash at 1k / 5k / 10k / 50k / 100k hands.
#   Tournaments: each entry is one of YOUR real $5-60 results (cashier, bounties included), drawn at random and
#                scaled to the stake being played. Re-entries come along with the result they belong to.
#   Cash:        100-hand blocks with your own spread; the win rate drops a little at each step up (tougher games).
# Output: data/reports/sims/ladder_report.html (+ PNG charts and summary CSVs beside it).

args <- commandArgs(trailingOnly = TRUE)
ROOT <- if (length(args)) args[1] else "."
suppressPackageStartupMessages({ library(ggplot2); library(dplyr); library(tidyr); library(scales) })
set.seed(42)

# ---- settings: edit here ------------------------------------------------------------------------------------
N_SIMS            <- 1000
HOURS_PER_WEEK    <- c(20, 30)           # 4-6 h a day, 5 days a week
CASH_HANDS_PER_HR <- 280                 # 4 tables
MTT_PER_HR        <- 2.7                 # ~1.5 h per entry, 4 at once

MTT <- list(
  levels      = data.frame(name = c("$5.50", "$11", "$22", "$33", "$55"), unit = c(5.5, 11, 22, 33, 55)),
  start       = 1100,                    # 200 buy-ins at $5.50
  up          = 200,                     # move up when bankroll >= 200 buy-ins of the NEXT stake
  down        = 150,                     # drop back when bankroll < 150 buy-ins of the current stake
  modest_roi  = 0.15,
  checkpoints = c(1000, 5000, 10000), rec_every = 50)

CASH <- list(
  levels      = data.frame(name = c("2¢/5¢", "5¢/10¢", "10¢/25¢", "25¢/50¢"), unit = c(0.05, 0.10, 0.25, 0.50)),
  start       = 250,                     # 50 buy-ins at 2c/5c
  up          = 50,                      # move up at 50 buy-ins (100 bb) of the next stake
  down        = 40,                      # drop back under 40 buy-ins of the current stake
  wr_drop     = 1.5,                     # bb/100 lost per step up (tougher players, similar rake)
  modest_wr   = 5,
  checkpoints = c(1000, 5000, 10000, 50000, 100000), rec_every = 10)   # rec_every in 100-hand blocks

# ---- palette (reference light palette: ordinal blue ramp for stakes, neutral grey for busted) -----------------
INK <- "#0b0b0b"; INK2 <- "#52514e"; MUTED <- "#898781"; GRID <- "#e1e0d9"; SURFACE <- "#fcfcfb"
BLUE_BAND90 <- "#cde2fb"; BLUE_BAND50 <- "#86b6ef"; BLUE_LINE <- "#1c5cab"; BUSTED <- "#c3c2b7"
RAMP <- list(`4` = c("#86b6ef", "#3987e5", "#1c5cab", "#0d366b"),
             `5` = c("#86b6ef", "#5598e7", "#2a78d6", "#1c5cab", "#0d366b"))

# ---- inputs -----------------------------------------------------------------------------------------------------
mtt  <- read.csv(file.path(ROOT, "data", "sims", "mtt_5_60.csv"))
cash <- read.csv(file.path(ROOT, "data", "sims", "cash_params.csv"))
OUT  <- file.path(ROOT, "data", "reports", "sims"); dir.create(OUT, recursive = TRUE, showWarnings = FALSE)

# ---- engine -----------------------------------------------------------------------------------------------------
pick_level <- function(b, lv, buyin, up, down) {
  L <- length(buyin)
  for (k in seq_len(L)) { go <- lv < L & b >= up * buyin[pmin(lv + 1, L)]; lv[go] <- lv[go] + 1L }
  for (k in seq_len(L)) { go <- lv > 1 & b < down * buyin[lv];             lv[go] <- lv[go] - 1L }
  lv
}

# step(lv, i) returns each run's $ result for one step at its current level
run_ladder <- function(cfg, buyin, n_steps, step) {
  b <- rep(cfg$start, N_SIMS); alive <- rep(TRUE, N_SIMS)
  lv <- pick_level(b, rep(1L, N_SIMS), buyin, cfg$up, cfg$down)
  rec <- seq(0, n_steps, by = cfg$rec_every)
  B <- matrix(NA_real_, length(rec), N_SIMS); LV <- matrix(NA_integer_, length(rec), N_SIMS)
  B[1, ] <- b; LV[1, ] <- lv
  for (i in seq_len(n_steps)) {
    b <- ifelse(alive, b + step(lv, i), b)
    alive <- alive & b >= buyin[1]
    b <- pmax(b, 0)
    lv <- pick_level(b, lv, buyin, cfg$up, cfg$down)
    if (i %% cfg$rec_every == 0) { k <- i / cfg$rec_every + 1; B[k, ] <- b; LV[k, ] <- ifelse(alive, lv, 0L) }
  }
  list(step = rec, B = B, LV = LV)
}

# tournaments: one real result per entry, scaled to the stake
mtt_buyin <- MTT$levels$unit
sim_mtt <- function(cost, ret) {
  run_ladder(MTT, mtt_buyin, max(MTT$checkpoints), function(lv, i) {
    j <- sample.int(length(cost), N_SIMS, replace = TRUE)
    (ret[j] - cost[j]) * mtt_buyin[lv]
  })
}
top3 <- order((mtt$return_bi - mtt$cost_bi) * mtt$buyin, decreasing = TRUE)[1:3]   # biggest by $, as in notebook 05
flat_roi <- function(c, r) sum(r) / sum(c) - 1
k_modest <- (1 + MTT$modest_roi) * sum(mtt$cost_bi) / sum(mtt$return_bi)
mtt_scen <- list(
  list(name = sprintf("Your full history (%+.0f%% ROI)", 100 * flat_roi(mtt$cost_bi, mtt$return_bi)),
       cost = mtt$cost_bi, ret = mtt$return_bi),
  list(name = sprintf("Without your 3 biggest scores (%+.0f%%)", 100 * flat_roi(mtt$cost_bi[-top3], mtt$return_bi[-top3])),
       cost = mtt$cost_bi[-top3], ret = mtt$return_bi[-top3]),
  list(name = sprintf("Modest winner (%+.0f%%)", 100 * MTT$modest_roi),
       cost = mtt$cost_bi, ret = mtt$return_bi * k_modest))

# cash: 100-hand blocks, normal with your spread
cash_bb <- CASH$levels$unit; cash_buyin <- 100 * cash_bb
sim_cash <- function(wr0) {
  run_ladder(CASH, cash_buyin, max(CASH$checkpoints) / 100, function(lv, i) {
    rnorm(N_SIMS, wr0 - CASH$wr_drop * (lv - 1), cash$sd_bb100) * cash_bb[lv]
  })
}
cash_scen <- list(
  list(name = sprintf("Your estimate, uncertain (%+.1f ± %.0f bb/100)", cash$wr_bb100, 1.96 * cash$se_bb100),
       wr = rnorm(N_SIMS, cash$wr_bb100, cash$se_bb100)),
  list(name = "Breakeven (0 bb/100)", wr = rep(0, N_SIMS)),
  list(name = sprintf("Modest winner (%+.0f bb/100)", CASH$modest_wr), wr = rep(CASH$modest_wr, N_SIMS)))

# ---- run ----------------------------------------------------------------------------------------------------------
t0 <- Sys.time()
mtt_runs  <- lapply(mtt_scen,  function(s) { r <- sim_mtt(s$cost, s$ret); r$scenario <- s$name; r$units <- r$step; r })
cash_runs <- lapply(cash_scen, function(s) { r <- sim_cash(s$wr);        r$scenario <- s$name; r$units <- r$step * 100; r })
cat(sprintf("simulated %d runs x %d scenarios for each game in %.0fs\n", N_SIMS, 3, as.numeric(Sys.time() - t0, units = "secs")))

# ---- tidy -----------------------------------------------------------------------------------------------------------
bands <- function(runs) bind_rows(lapply(runs, function(r) {
  q <- apply(r$B, 1, quantile, probs = c(.05, .25, .5, .75, .95))
  data.frame(scenario = r$scenario, units = r$units, q05 = q[1, ], q25 = q[2, ], q50 = q[3, ], q75 = q[4, ], q95 = q[5, ])
}))
paths <- function(runs, n = 12) bind_rows(lapply(runs, function(r)
  data.frame(scenario = r$scenario, units = rep(r$units, n), run = rep(seq_len(n), each = length(r$units)),
             bankroll = as.vector(r$B[, seq_len(n)]))))
mix <- function(runs, names) bind_rows(lapply(runs, function(r) {
  lv <- factor(as.vector(r$LV), levels = c(0, seq_along(names)), labels = c("Busted", names))
  data.frame(scenario = r$scenario, units = rep(r$units, N_SIMS), stake = lv) |>
    count(scenario, units, stake, .drop = FALSE) |> mutate(share = n / N_SIMS)
}))
weeks <- function(hours) {
  w <- hours / rev(HOURS_PER_WEEK)
  if (w[2] < 1) "under 1" else if (w[2] < 10) sprintf("%.1f–%.1f", w[1], w[2]) else sprintf("%.0f–%.0f", w[1], w[2])
}
summary_tbl <- function(runs, cfg, per_hr, unit_word) bind_rows(lapply(runs, function(r) {
  bind_rows(lapply(cfg$checkpoints, function(cp) {
    k <- match(cp, r$units); b <- r$B[k, ]; lv <- r$LV[k, ]
    top <- nrow(cfg$levels); common <- as.integer(names(which.max(table(lv))))
    data.frame(scenario = r$scenario,
               checkpoint = paste(formatC(cp, format = "d", big.mark = ","), unit_word),
               `weeks on your schedule` = weeks(cp / per_hr),
               `bad run (1 in 20)` = dollar(quantile(b, .05), accuracy = 1),
               `middle` = dollar(median(b), accuracy = 1),
               `good run (1 in 20)` = dollar(quantile(b, .95), accuracy = 1),
               `ahead of start` = percent(mean(b > cfg$start), accuracy = 1),
               busted = percent(mean(lv == 0), accuracy = 1),
               `most common stake` = if (common == 0) "busted" else cfg$levels$name[common],
               `at top stake` = percent(mean(lv == top), accuracy = 1),
               check.names = FALSE)
  }))
}))

# ---- charts -----------------------------------------------------------------------------------------------------------
k_lab <- function(x) ifelse(x >= 1000, paste0(x / 1000, "k"), x)
base_theme <- theme_minimal(base_size = 11, base_family = "sans") + theme(
  plot.background = element_rect(fill = SURFACE, colour = NA), panel.grid.minor = element_blank(),
  panel.grid.major = element_line(colour = GRID, linewidth = .3), axis.text = element_text(colour = MUTED),
  axis.title = element_text(colour = INK2), strip.text = element_text(colour = INK, face = "bold", hjust = 0),
  plot.title = element_text(colour = INK, face = "bold"), plot.subtitle = element_text(colour = INK2),
  legend.text = element_text(colour = INK2), legend.title = element_text(colour = INK2), legend.position = "top")

in_order <- function(df, runs) mutate(df, scenario = factor(scenario, levels = sapply(runs, `[[`, "scenario")))
money_breaks <- c(0, 100, 250, 1000, 2500, 10000, 25000, 100000, 250000, 1e6)

fan_chart <- function(runs, cfg, xlab, title, file) {
  bd <- bands(runs) |> filter(units >= min(cfg$checkpoints)) |> in_order(runs)
  pa <- paths(runs) |> filter(units >= min(cfg$checkpoints)) |> in_order(runs)
  g <- ggplot(bd, aes(units)) +
    geom_ribbon(aes(ymin = q05, ymax = q95, fill = "90% of runs")) +
    geom_ribbon(aes(ymin = q25, ymax = q75, fill = "middle 50%")) +
    geom_line(data = pa, aes(y = bankroll, group = run), colour = MUTED, linewidth = .25, alpha = .45) +
    geom_line(aes(y = q50, colour = "middle run"), linewidth = .9) +
    geom_hline(yintercept = cfg$start, colour = INK2, linetype = "dotted", linewidth = .4) +
    facet_wrap(~scenario, nrow = 1) +
    scale_x_log10(breaks = cfg$checkpoints, labels = k_lab) +
    scale_y_continuous(trans = pseudo_log_trans(sigma = cfg$start / 10), breaks = money_breaks,
                       labels = dollar_format(accuracy = 1)) +
    scale_fill_manual(NULL, values = c(`90% of runs` = BLUE_BAND90, `middle 50%` = BLUE_BAND50)) +
    scale_colour_manual(NULL, values = c(`middle run` = BLUE_LINE)) +
    labs(x = xlab, y = "bankroll (compressed scale)", title = title,
         subtitle = sprintf("%s simulated runs per panel · grey lines: 12 individual runs · dotted: starting bankroll %s",
                            format(N_SIMS, big.mark = ","), dollar(cfg$start))) +
    base_theme
  ggsave(file.path(OUT, file), g, width = 12, height = 4.6, dpi = 150, bg = SURFACE)
}
mix_chart <- function(runs, cfg, xlab, title, file) {
  names <- cfg$levels$name
  m <- mix(runs, names) |> filter(units >= min(cfg$checkpoints)) |> mutate(stake = factor(stake, levels = c("Busted", names))) |> in_order(runs)
  cols <- c(Busted = BUSTED, setNames(RAMP[[as.character(length(names))]], names))
  g <- ggplot(m, aes(units, share, fill = stake)) +
    geom_area(colour = SURFACE, linewidth = .5) +
    facet_wrap(~scenario, nrow = 1) +
    scale_x_log10(breaks = cfg$checkpoints, labels = k_lab) +
    scale_y_continuous(labels = percent, expand = c(0, 0)) +
    scale_fill_manual("stake", values = cols, breaks = c(names, "Busted")) +
    labs(x = xlab, y = "share of runs", title = title,
         subtitle = sprintf("Move up at %d buy-ins of the next stake, drop back under %d of the current one", cfg$up, cfg$down)) +
    base_theme
  ggsave(file.path(OUT, file), g, width = 12, height = 4.6, dpi = 150, bg = SURFACE)
}

fan_chart(mtt_runs, MTT, "tournaments played (log scale)", "Tournaments: bankroll after 1k, 5k and 10k entries", "mtt_bankroll.png")
mix_chart(mtt_runs, MTT, "tournaments played (log scale)", "Tournaments: which stake the runs are playing", "mtt_stakes.png")
fan_chart(cash_runs, CASH, "hands played (log scale)", "Cash: bankroll from 1k to 100k hands", "cash_bankroll.png")
mix_chart(cash_runs, CASH, "hands played (log scale)", "Cash: which stake the runs are playing", "cash_stakes.png")

mtt_sum  <- summary_tbl(mtt_runs,  MTT,  MTT_PER_HR,        "entries")
cash_sum <- summary_tbl(cash_runs, CASH, CASH_HANDS_PER_HR, "hands")
write.csv(mtt_sum,  file.path(OUT, "mtt_summary.csv"),  row.names = FALSE)
write.csv(cash_sum, file.path(OUT, "cash_summary.csv"), row.names = FALSE)

# ---- report -------------------------------------------------------------------------------------------------------------
html_table <- function(df) {
  esc <- function(x) gsub("<", "&lt;", gsub("&", "&amp;", x))
  head <- paste0("<tr>", paste0("<th>", esc(names(df)), "</th>", collapse = ""), "</tr>")
  rows <- apply(df, 1, function(r) paste0("<tr>", paste0("<td>", esc(r), "</td>", collapse = ""), "</tr>"))
  paste0("<table>", head, paste(rows, collapse = ""), "</table>")
}
html <- c(
  "<!doctype html><html><head><meta charset='utf-8'><title>Stakes-ladder simulations</title><style>",
  "body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;background:#f9f9f7;color:#0b0b0b;max-width:1240px;margin:24px auto;padding:0 16px;line-height:1.45}",
  "h1{font-size:24px;margin-bottom:4px}h2{font-size:18px;margin-top:36px}p,li{color:#52514e}img{width:100%;border:1px solid rgba(11,11,11,.1);border-radius:6px;margin:8px 0}",
  "table{border-collapse:collapse;font-size:13px;margin:8px 0 20px;font-variant-numeric:tabular-nums;background:#fcfcfb}",
  "th,td{padding:5px 10px;border-bottom:1px solid #e1e0d9;text-align:right}th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left}",
  "th{color:#52514e;font-weight:600}</style></head><body>",
  "<h1>Stakes-ladder simulations</h1>",
  sprintf("<p>%s simulated futures per scenario, moving up and down the stakes as the bankroll allows. Weeks assume %d–%d hours a week on that game alone (%s cash hands an hour, %.1f tournaments an hour). Generated %s.</p>",
          format(N_SIMS, big.mark = ","), HOURS_PER_WEEK[1], HOURS_PER_WEEK[2], CASH_HANDS_PER_HR, MTT_PER_HR, format(Sys.time(), "%Y-%m-%d %H:%M")),
  "<h2>Tournaments: $5–60, climbing from $5.50</h2>",
  sprintf("<p>Each entry is one of your %d real $5–60 results (cashier, bounties included), picked at random and scaled to the stake being played. Start %s; move up at %d buy-ins of the next stake (%s), drop back under %d of the current one.</p>",
          nrow(mtt), dollar(MTT$start), MTT$up, paste(MTT$levels$name, collapse = " → "), MTT$down),
  "<img src='mtt_bankroll.png'><img src='mtt_stakes.png'>", html_table(mtt_sum),
  "<h2>Cash: online, climbing from 2¢/5¢</h2>",
  sprintf("<p>100-hand blocks with your spread (%.0f bb/100, from %s hands at 2¢/5¢ and below). The win rate drops %.1f bb/100 at each step up. Start %s; move up at %d buy-ins of the next stake (%s), drop back under %d.</p>",
          cash$sd_bb100, format(cash$hands, big.mark = ","), CASH$wr_drop, dollar(CASH$start), CASH$up, paste(CASH$levels$name, collapse = " → "), CASH$down),
  "<img src='cash_bankroll.png'><img src='cash_stakes.png'>", html_table(cash_sum),
  "<h2>How to read this</h2><ul>",
  "<li><b>Middle</b> is the typical run; <b>bad run / good run</b> are the 1-in-20 ends. The spread between them is variance, not skill.</li>",
  "<li><b>Busted</b> means the bankroll fell below one buy-in at the lowest stake with no top-up. Topping up from income makes the real risk lower.</li>",
  "<li>The scenarios are \"what if\" versions of you. Your past doesn't settle which one is true: that's the point of watching the checkpoints.</li>",
  "</ul></body></html>")
writeLines(html, file.path(OUT, "ladder_report.html"), useBytes = FALSE)
cat("written:", file.path(OUT, "ladder_report.html"), "\n")
