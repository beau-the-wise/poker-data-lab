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
HOURS_PER_DAY     <- c(4, 6)             # session length, shortest to longest
DAYS_PER_WEEK     <- 5
HOURS_PER_WEEK    <- HOURS_PER_DAY * DAYS_PER_WEEK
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
  checkpoints = c(1000, 5000, 10000, 50000, 100000), rec_every = 5)    # rec_every in 100-hand blocks

# ---- palette ------------------------------------------------------------------------------------------------------
# Blue = winning, red = losing (colorblind-safe pair: worst-case CVD ΔE 21.6). Blue and red mean nothing else here:
# uncertainty bands are neutral grey, stakes use a violet ramp (light = low stake), busted is the loss red.
INK <- "#0b0b0b"; INK2 <- "#52514e"; MUTED <- "#898781"; GRID <- "#e1e0d9"; SURFACE <- "#fcfcfb"
WIN <- "#2a78d6"; LOSS <- "#e34948"
BAND90 <- "#ebeae5"; MID_LINE <- "#6f6e69"                                # neutral (timing chart)
# running-total marks take the colour of their side of $0 (same values as tools/ladder_report.js)
SIDE_FILL <- c(`90win` = "#dde9f8", `90loss` = "#fadfde", `50win` = "#a9c8ee", `50loss` = "#f1adac")
SIDE_LINE <- c(pathwin = "#7ea8df", pathloss = "#e98f8e", midwin = "#2a78d6", midloss = "#e34948",
               histwin = "#174f94", histloss = "#a82a29")

# cut a line where it crosses $0 so each piece can take its side's colour: one row per segment
sign_segments <- function(df, x, y, groups) {
  bind_rows(lapply(split(df, df[groups], drop = TRUE), function(d) {
    d <- d[order(d[[x]]), ]; xs <- d[[x]]; ys <- d[[y]]; n <- length(xs)
    if (n < 2) return(NULL)
    cross <- which(sign(ys[-n]) * sign(ys[-1]) < 0)                       # segments that cross $0
    xc <- xs[cross] + ys[cross] / (ys[cross] - ys[cross + 1]) * (xs[cross + 1] - xs[cross])
    ord <- order(c(xs, xc)); X <- c(xs, xc)[ord]; Y <- c(ys, rep(0, length(xc)))[ord]
    m <- length(X)
    side <- ifelse((Y[-m] + Y[-1]) / 2 >= 0, "win", "loss")                # side of each segment
    piece <- cumsum(c(TRUE, side[-1] != side[-length(side)]))               # runs of same-side segments
    # one continuous path per piece (so dash patterns run on), sharing the crossing point with the next piece
    out <- bind_rows(lapply(unique(piece), function(p) {
      s <- which(piece == p); k <- c(s, max(s) + 1)
      data.frame(x = X[k], y = Y[k], side = side[s[1]], piece = p)
    }))
    cbind(d[rep(1, nrow(out)), groups, drop = FALSE], out)
  }))
}
BUSTED <- LOSS
STAKE_RAMP <- c("#b3a9ef", "#8a7ce4", "#6250d6", "#4636a8", "#2c2170")    # validated ordinal, light to dark
stake_cols <- function(low_to_high) setNames(STAKE_RAMP[round(seq(1, length(STAKE_RAMP), length.out = length(low_to_high)))], low_to_high)

# ---- inputs -----------------------------------------------------------------------------------------------------
mtt  <- read.csv(file.path(ROOT, "data", "sims", "mtt_5_60.csv"))
cash <- read.csv(file.path(ROOT, "data", "sims", "cash_params.csv"))
# your real running totals, drawn before the projections
mtt_hist  <- data.frame(units = seq_len(nrow(mtt)), total = cumsum((mtt$return_bi - mtt$cost_bi) * mtt$buyin))
cash_hist <- read.csv(file.path(ROOT, "data", "sims", "cash_history.csv"))

# the stakes you really played: rolling share of recent play at each stake
nearest_level <- function(x, units) vapply(x, function(v) which.min(abs(log(v / units))), integer(1))
roll_share <- function(lv, k, w) vapply(seq_along(lv), function(i) mean(lv[max(1, i - w + 1):i] == k), numeric(1))
mtt_lv <- nearest_level(mtt$buyin, MTT$levels$unit)
mtt_hist_mix <- data.frame(units = seq_along(mtt_lv), check.names = FALSE,
                           setNames(lapply(seq_len(nrow(MTT$levels)), function(k) roll_share(mtt_lv, k, 25)), MTT$levels$name))
attr(mtt_hist_mix, "window") <- "25 tournaments"
cash_hist_mix <- data.frame(units = cash_hist$units, `1¢/2¢` = cash_hist$share_1c2c, `2¢/5¢` = cash_hist$share_2c5c,
                            check.names = FALSE)
attr(cash_hist_mix, "window") <- "500 hands"

# a scenario's own history: "without your 3 biggest scores" leaves those tournaments out of your real line as well
mtt_hist_for <- function(drop = integer(0)) {
  keep <- setdiff(seq_len(nrow(mtt)), drop)
  net <- (mtt$return_bi[keep] - mtt$cost_bi[keep]) * mtt$buyin[keep]
  list(units = seq_along(keep), total = cumsum(net), buyin = mtt$buyin[keep], net = net,
       mix = setNames(lapply(seq_len(nrow(MTT$levels)), function(k) roll_share(mtt_lv[keep], k, 25)), MTT$levels$name))
}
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
       cost = mtt$cost_bi[-top3], ret = mtt$return_bi[-top3], hist_drop = top3),   # history drops them too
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
mtt_runs  <- lapply(mtt_scen,  function(s) { r <- sim_mtt(s$cost, s$ret); r$scenario <- s$name; r$units <- r$step
                                              r$hist_drop <- if (is.null(s$hist_drop)) integer(0) else s$hist_drop; r })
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
  if (w[2] < 1) {
    d <- ceiling(hours / rev(HOURS_PER_DAY))
    if (d[1] == d[2]) sprintf("%d playing day%s", d[1], if (d[1] > 1) "s" else "") else sprintf("%d–%d playing days", d[1], d[2])
  } else if (w[2] < 10) sprintf("%.1f–%.1f weeks", w[1], w[2]) else sprintf("%.0f–%.0f weeks", w[1], w[2])
}
summary_tbl <- function(runs, cfg, per_hr, unit_word) bind_rows(lapply(runs, function(r) {
  bind_rows(lapply(cfg$checkpoints, function(cp) {
    k <- match(cp, r$units); b <- r$B[k, ]; lv <- r$LV[k, ]
    top <- nrow(cfg$levels); common <- as.integer(names(which.max(table(lv))))
    data.frame(scenario = r$scenario,
               checkpoint = paste(formatC(cp, format = "d", big.mark = ","), unit_word),
               `time on your schedule` = weeks(cp / per_hr),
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
  legend.text = element_text(colour = INK2), legend.title = element_text(colour = INK2), legend.position = "top",
  panel.spacing.x = unit(1.6, "lines"))

in_order <- function(df, runs) mutate(df, scenario = factor(scenario, levels = sapply(runs, `[[`, "scenario")))
money_breaks <- c(-10000, -2500, -1000, -250, -100, 0, 100, 250, 1000, 2500, 10000, 25000, 100000, 250000, 1e6)

# Your real running total first, then the projections continuing from where it ends. The projections show what each
# scenario ADDS from today, playing a fresh ladder from the starting bankroll; a busted run ends at "today - start".
# x axis in two zones: your history to scale over the first quarter (0 to 1), then the projections over the rest
# (1 to 4) on a square-root scale, so 1k, 5k and 10k more entries all get room. The dashed line is today.
two_zone <- function(now, cfg) {
  cmax <- max(cfg$checkpoints)
  proj_x <- function(s) 1 + 3 * sqrt(s / cmax)
  half <- signif(now / 2, 1)
  at  <- c(half / now, 1, proj_x(cfg$checkpoints))
  lab <- c(formatC(half, format = "d", big.mark = ","), paste0("today\n", formatC(now, format = "d", big.mark = ",")),
           paste0("+", k_lab(cfg$checkpoints)))
  keep <- rep(FALSE, length(at)); last <- -Inf          # keep "today" and the last checkpoint; thin the rest
  for (i in seq_along(at)) if (at[i] - last > .35 || i == 2) { keep[i] <- TRUE; last <- at[i] }
  keep[length(at)] <- TRUE
  if (sum(keep) > 2 && at[length(at)] - max(at[keep][-sum(keep)]) < .35) keep[max(which(keep[-length(at)]))] <- FALSE
  list(proj_x = proj_x, breaks = at[keep], labels = lab[keep])
}

# hist_for(run) gives that scenario's real history (data frame: units, total)
fan_chart <- function(runs, cfg, hist_for, xlab, title, file) {
  parts <- lapply(runs, function(r) {
    h <- hist_for(r); now <- max(h$units); off <- tail(h$total, 1) - cfg$start; z <- two_zone(now, cfg)
    list(h  = data.frame(scenario = r$scenario, units = h$units / now, total = h$total),
         bd = bands(list(r)) |> mutate(units = z$proj_x(units), across(q05:q95, ~ .x + off)),
         pa = paths(list(r)) |> mutate(units = z$proj_x(units), bankroll = bankroll + off))
  })
  hist <- bind_rows(lapply(parts, `[[`, "h")) |> in_order(runs)
  bd <- bind_rows(lapply(parts, `[[`, "bd")) |> in_order(runs)
  pa <- bind_rows(lapply(parts, `[[`, "pa")) |> in_order(runs)
  z <- two_zone(max(hist_for(runs[[1]])$units), cfg)
  at <- z$breaks; lab <- z$labels; keep <- rep(TRUE, length(at))
  now <- 1
  # every mark is coloured by its side of $0: bands are split at $0, lines are cut where they cross it
  ribbons <- bind_rows(
    transmute(bd, scenario, units, band = "90", side = "win",  lo = pmax(q05, 0), hi = pmax(q95, 0)),
    transmute(bd, scenario, units, band = "90", side = "loss", lo = pmin(q05, 0), hi = pmin(q95, 0)),
    transmute(bd, scenario, units, band = "50", side = "win",  lo = pmax(q25, 0), hi = pmax(q75, 0)),
    transmute(bd, scenario, units, band = "50", side = "loss", lo = pmin(q25, 0), hi = pmin(q75, 0))) |>
    mutate(key = paste0(band, side))
  runs_seg <- sign_segments(pa, "units", "bankroll", c("scenario", "run"))
  mid_seg  <- sign_segments(bd, "units", "q50", "scenario")
  hist_seg <- sign_segments(hist, "units", "total", "scenario")
  g <- ggplot() +
    geom_ribbon(data = filter(ribbons, band == "90"), aes(units, ymin = lo, ymax = hi, group = side, fill = key)) +
    geom_ribbon(data = filter(ribbons, band == "50"), aes(units, ymin = lo, ymax = hi, group = side, fill = key)) +
    geom_path(data = runs_seg, aes(x, y, group = interaction(run, piece), colour = paste0("path", side)), linewidth = .3, alpha = .8) +
    geom_path(data = mid_seg, aes(x, y, group = piece, colour = paste0("mid", side)), linewidth = 1, linetype = "42") +
    geom_hline(yintercept = 0, colour = INK2, linewidth = .4) +
    geom_vline(xintercept = now, colour = INK2, linetype = "dashed", linewidth = .4) +
    geom_path(data = hist_seg, aes(x, y, group = piece, colour = paste0("hist", side)), linewidth = 1, lineend = "round") +
    annotate("label", x = Inf, y = 0, label = "▲ winning", vjust = -.35, hjust = 1.04, colour = WIN, fill = SURFACE,
             border.colour = NA, size = 3, fontface = "bold", label.padding = unit(.12, "lines")) +
    annotate("label", x = Inf, y = 0, label = "▼ losing", vjust = 1.35, hjust = 1.05, colour = LOSS, fill = SURFACE,
             border.colour = NA, size = 3, fontface = "bold", label.padding = unit(.12, "lines")) +
    facet_wrap(~scenario, nrow = 1) +
    scale_x_continuous(breaks = at[keep], labels = lab[keep], expand = expansion(mult = c(.01, .02))) +
    scale_y_continuous(trans = pseudo_log_trans(sigma = cfg$start / 10), breaks = money_breaks,
                       labels = dollar_format(accuracy = 1)) +
    scale_fill_manual(values = SIDE_FILL, guide = "none") +
    scale_colour_manual(values = SIDE_LINE, guide = "none") +
    labs(x = xlab, y = "running total, $ (compressed scale)", title = title,
         subtitle = sprintf(paste0("▲ Blue above $0, ▼ red below. Thick solid line: your real results · dashed: middle run · thin: 12 individual runs · ",
                                   "shading: middle 50%% / 90%% of runs.\nRight of the dashed line: %s simulated runs per panel, each a fresh %s ladder ",
                                   "from %s (a busted run ends %s below today)."),
                            format(N_SIMS, big.mark = ","), dollar(cfg$start), cfg$levels$name[1], dollar(cfg$start))) +
    base_theme
  ggsave(file.path(OUT, file), g, width = 12, height = 4.8, dpi = 150, bg = SURFACE)
}
# Which stake: your real mix first (rolling share of recent play), then the share of simulated runs at each stake.
mix_chart <- function(runs, cfg, hist_mix, xlab, title, file) {
  names <- cfg$levels$name; now <- max(hist_mix$units); z <- two_zone(now, cfg)
  low_to_high <- unique(c(setdiff(names(hist_mix)[-1], names), names))      # history-only stakes (1¢/2¢) sit lowest
  stack <- c("Busted", rev(low_to_high))                                   # first level is drawn on top
  m <- mix(runs, names) |> mutate(units = z$proj_x(units), stake = factor(as.character(stake), levels = stack)) |> in_order(runs)
  h <- hist_mix |> pivot_longer(-units, names_to = "stake", values_to = "share") |>
    mutate(units = units / now, stake = factor(stake, levels = stack))
  cols <- c(Busted = BUSTED, stake_cols(low_to_high))[stack]
  g <- ggplot(m, aes(units, share, fill = stake)) +
    geom_area(colour = SURFACE, linewidth = .3) +
    geom_area(data = h, colour = NA) +
    geom_vline(xintercept = 1, colour = INK2, linetype = "dashed", linewidth = .4) +
    facet_wrap(~scenario, nrow = 1) +
    scale_x_continuous(breaks = z$breaks, labels = z$labels, expand = expansion(mult = c(.01, .02))) +
    scale_y_continuous(labels = percent, expand = c(0, 0)) +
    scale_fill_manual("stake", values = cols, breaks = c(low_to_high, "Busted")) +
    labs(x = xlab, y = "share", title = title,
         subtitle = sprintf(paste0("Left of the dashed line: the stakes you really played (last %s). Right: share of the simulated runs ",
                                   "at each stake.\nMove up at %d buy-ins of the next stake, drop back under %d of the current one."),
                            attr(hist_mix, "window"), cfg$up, cfg$down)) +
    base_theme
  ggsave(file.path(OUT, file), g, width = 12, height = 4.8, dpi = 150, bg = SURFACE)
}

fan_chart(mtt_runs, MTT, function(r) as.data.frame(mtt_hist_for(r$hist_drop)[c("units", "total")]), "$5–60 tournaments: played so far (to scale)  |  more from today (stretched)",
          "Tournaments: your results so far, then 1k, 5k and 10k more entries", "mtt_bankroll.png")
mix_chart(mtt_runs, MTT, mtt_hist_mix, "$5–60 tournaments: played so far (to scale)  |  more from today (stretched)",
          "Tournaments: the stakes you played, then the stakes the runs climb to", "mtt_stakes.png")
fan_chart(cash_runs, CASH, function(r) cash_hist, "hands at 2¢/5¢ and below: played so far (to scale)  |  more from today (stretched)",
          "Cash: your results so far, then 1k to 100k more hands", "cash_bankroll.png")
mix_chart(cash_runs, CASH, cash_hist_mix, "hands at 2¢/5¢ and below: played so far (to scale)  |  more from today (stretched)",
          "Cash: the stakes you played, then the stakes the runs climb to", "cash_stakes.png")

mtt_sum  <- summary_tbl(mtt_runs,  MTT,  MTT_PER_HR,        "entries")
cash_sum <- summary_tbl(cash_runs, CASH, CASH_HANDS_PER_HR, "hands")
write.csv(mtt_sum,  file.path(OUT, "mtt_summary.csv"),  row.names = FALSE)
write.csv(cash_sum, file.path(OUT, "cash_summary.csv"), row.names = FALSE)

# ---- timing: how long each volume milestone takes on your schedule -----------------------------------------------------
TODAY <- Sys.Date()
timing_games <- list(
  list(id = "cash", title = "Cash hands (4 tables)", unit = "hand", units = "hands", per_hr = CASH_HANDS_PER_HR, milestones = CASH$checkpoints),
  list(id = "mtt", title = "Tournaments (4 at once)", unit = "tournament", units = "tournaments", per_hr = MTT_PER_HR, milestones = MTT$checkpoints))
when <- function(weeks) format(TODAY + round(weeks * 7), "%b %d, %Y")
timing_tbl <- bind_rows(lapply(timing_games, function(t) bind_rows(lapply(t$milestones, function(m) {
  h <- m / t$per_hr; w <- h / rev(HOURS_PER_WEEK)
  data.frame(game = sub(" \\(.*", "", t$title), `from today` = paste0("+", formatC(m, format = "d", big.mark = ","), " ", t$units),
             `hours of play` = formatC(round(h), format = "d", big.mark = ","), `time on your schedule` = weeks(h),
             `reached between` = paste(when(w[1]), "and", when(w[2])), check.names = FALSE)
}))))
write.csv(timing_tbl, file.path(OUT, "timing.csv"), row.names = FALSE)

timing_png <- function() {
  df <- bind_rows(lapply(timing_games, function(t) {
    wmax <- max(t$milestones) / t$per_hr / HOURS_PER_WEEK[1] * 1.04
    w <- seq(0, wmax, length.out = 200)
    top <- max(t$milestones) * 1.04
    data.frame(game = t$title, weeks = w, fast = ifelse(w * HOURS_PER_WEEK[2] * t$per_hr <= top, w * HOURS_PER_WEEK[2] * t$per_hr, NA),
               slow = w * HOURS_PER_WEEK[1] * t$per_hr, wmax = wmax, top = top)
  })) |> mutate(game = factor(game, levels = sapply(timing_games, `[[`, "title")))
  # one bracket per milestone, from the 6-hour-day week to the 4-hour-day week; labels skipped where they'd collide
  ms <- bind_rows(lapply(timing_games, function(t) {
    m <- sort(t$milestones, decreasing = TRUE); wmax <- max(m) / t$per_hr / HOURS_PER_WEEK[1] * 1.04
    show <- logical(length(m)); last <- Inf
    for (i in seq_along(m)) if (last - m[i] >= max(m) * .095) { show[i] <- TRUE; last <- m[i] }
    a <- m / t$per_hr / HOURS_PER_WEEK[2]; b <- m / t$per_hr / HOURS_PER_WEEK[1]
    lab <- paste0("+", k_lab(m), ": ", vapply(m, function(v) weeks(v / t$per_hr), ""))
    right <- b + wmax * (.02 + nchar(lab) * .0105) < wmax
    data.frame(game = t$title, m, a, b, show, lab, right, x = ifelse(right, b + wmax * .015, a - wmax * .015))
  })) |> mutate(game = factor(game, levels = levels(df$game)))
  g <- ggplot(df, aes(weeks)) +
    geom_hline(data = ms, aes(yintercept = m), colour = GRID, linewidth = .4, linetype = "dotted") +
    geom_ribbon(aes(ymin = pmin(slow, top), ymax = ifelse(is.na(fast), top, fast)), fill = BAND90) +
    geom_line(aes(y = fast, linetype = sprintf("%d h a day", HOURS_PER_DAY[2])), colour = MID_LINE, linewidth = .8, na.rm = TRUE) +
    geom_line(aes(y = slow, linetype = sprintf("%d h a day", HOURS_PER_DAY[1])), colour = MID_LINE, linewidth = .8) +
    geom_segment(data = ms, aes(x = a, xend = b, y = m, yend = m), colour = INK, linewidth = .8) +
    geom_point(data = tidyr::pivot_longer(ms, c(a, b), values_to = "wk"), aes(x = wk, y = m), colour = INK, size = 1.8) +
    geom_text(data = filter(ms, show), aes(x = x, y = m, label = lab, hjust = ifelse(right, 0, 1)), size = 3.2, colour = INK,
              fontface = "bold") +
    facet_wrap(~game, scales = "free", nrow = 1) +
    scale_y_continuous(labels = function(x) k_lab(x), expand = expansion(mult = c(0, .06))) +
    scale_x_continuous(expand = expansion(mult = c(0, .02))) +
    scale_linetype_manual(NULL, values = setNames(c("solid", "22"), sprintf("%d h a day", rev(HOURS_PER_DAY)))) +
    labs(x = "weeks from today", y = "volume from today", title = "How long it takes on your schedule",
         subtitle = sprintf("%d–%d hours a day, %d days a week, all of it on that game · %d cash hands an hour · %.1f tournaments an hour",
                            HOURS_PER_DAY[1], HOURS_PER_DAY[2], DAYS_PER_WEEK, CASH_HANDS_PER_HR, MTT_PER_HR)) +
    base_theme
  ggsave(file.path(OUT, "timing.png"), g, width = 12, height = 4.4, dpi = 150, bg = SURFACE)
}
timing_png()

# ---- interactive chart data (drawn by tools/ladder_report.js inside the report) -----------------------------------------
N_PATHS <- 12
game_data <- function(id, title, runs, cfg, hist, hist_mix, extra, unit, unit_pl, per_hr) {
  names <- cfg$levels$name
  low_to_high <- unique(c(setdiff(names(hist_mix)[-1], names), names))
  list(
    id = id, title = title, unit = unit, units = unit_pl, now = max(hist$units), cmax = max(cfg$checkpoints),
    checkpoints = cfg$checkpoints, start = cfg$start, sigma = cfg$start / 10, first = names[1],
    hoursPerUnit = 1 / per_hr, hoursPerWeek = HOURS_PER_WEEK, window = attr(hist_mix, "window"),
    stakes = low_to_high,
    colors = as.list(c(Busted = BUSTED, stake_cols(low_to_high))[c(low_to_high, "Busted")]),
    hist = c(list(x = hist$units, total = round(hist$total, 2),
                  mix = lapply(as.list(hist_mix[-1]), round, 3)), extra),
    scen = lapply(runs, function(r) {
      q <- apply(r$B, 1, quantile, probs = c(.05, .25, .5, .75, .95))
      own <- if (length(r$hist_drop)) mtt_hist_for(r$hist_drop) else NULL      # this scenario's own history, if different
      c(if (!is.null(own)) list(hist = list(x = own$units, total = round(own$total, 2), buyin = own$buyin,
                                            net = round(own$net, 2), mix = lapply(own$mix, round, 3))),
        list(name = r$scenario, x = r$units,
           q05 = round(q[1, ], 2), q25 = round(q[2, ], 2), q50 = round(q[3, ], 2), q75 = round(q[4, ], 2), q95 = round(q[5, ], 2),
           paths = lapply(seq_len(N_PATHS), function(i) list(run = i, y = round(r$B[, i], 2), lv = r$LV[, i])),
           mix = c(setNames(lapply(seq_along(names), function(k) round(rowMeans(r$LV == k), 3)), names),
                   list(Busted = round(rowMeans(r$LV == 0), 3)))))
    }))
}
chart_data <- list(
  timing = list(today = format(TODAY), hoursPerDay = HOURS_PER_DAY, daysPerWeek = DAYS_PER_WEEK,
                games = lapply(timing_games, function(t) list(id = t$id, title = t$title, unit = t$unit, units = t$units,
                                                              perHour = t$per_hr, milestones = t$milestones))),
  games = list(
  game_data("mtt", "Tournaments", mtt_runs, MTT, mtt_hist, mtt_hist_mix,
            list(buyin = mtt$buyin, net = round((mtt$return_bi - mtt$cost_bi) * mtt$buyin, 2)),
            "tournament", "tournaments", MTT_PER_HR),
  game_data("cash", "Cash", cash_runs, CASH, cash_hist, cash_hist_mix, list(), "hand", "hands", CASH_HANDS_PER_HR)))
chart_json <- gsub("</", "<\\/", jsonlite::toJSON(chart_data, auto_unbox = TRUE, digits = NA, na = "null"), fixed = TRUE)
chart_js <- paste(readLines(file.path(ROOT, "tools", "ladder_report.js"), encoding = "UTF-8", warn = FALSE), collapse = "\n")

# ---- report -------------------------------------------------------------------------------------------------------------
# start: bankroll columns are marked winning (▲ blue) above it and losing (▼ red) below it; any busted share is red
html_table <- function(df, start = NULL) {
  esc <- function(x) gsub("<", "&lt;", gsub("&", "&amp;", x))
  money_cols <- c("bad run (1 in 20)", "middle", "good run (1 in 20)")
  cell <- function(col, v) {
    if (!is.null(start) && col %in% money_cols) {
      x <- as.numeric(gsub("[$,]", "", v))
      if (!is.na(x) && x != start) return(sprintf("<td class='%s'>%s %s</td>", if (x > start) "win" else "loss", if (x > start) "▲" else "▼", esc(v)))
    }
    if (col == "busted" && v != "0%") return(sprintf("<td class='loss'>%s</td>", esc(v)))
    paste0("<td>", esc(v), "</td>")
  }
  head <- paste0("<tr>", paste0("<th>", esc(names(df)), "</th>", collapse = ""), "</tr>")
  rows <- vapply(seq_len(nrow(df)), function(i)
    paste0("<tr>", paste(vapply(names(df), function(col) cell(col, as.character(df[[col]][i])), ""), collapse = ""), "</tr>"), "")
  paste0("<table>", head, paste(rows, collapse = ""), "</table>")
}
html <- c(
  "<!doctype html><html><head><meta charset='utf-8'><title>Stakes-ladder simulations</title><style>",
  "body{font-family:system-ui,-apple-system,'Segoe UI',sans-serif;background:#f9f9f7;color:#0b0b0b;max-width:1240px;margin:24px auto;padding:0 16px;line-height:1.45}",
  "h1{font-size:24px;margin-bottom:4px}h2{font-size:18px;margin-top:36px}p,li{color:#52514e}img{width:100%;border:1px solid rgba(11,11,11,.1);border-radius:6px;margin:8px 0}",
  "table{border-collapse:collapse;font-size:13px;margin:8px 0 20px;font-variant-numeric:tabular-nums;background:#fcfcfb}",
  "th,td{padding:5px 10px;border-bottom:1px solid #e1e0d9;text-align:right}th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){text-align:left}",
  "th{color:#52514e;font-weight:600}",
  ".game{background:#fcfcfb;border:1px solid rgba(11,11,11,.1);border-radius:8px;padding:14px 16px;margin:12px 0}",
  ".controls{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-bottom:6px}.controls .sep{flex:1}",
  ".controls button{font:inherit;font-size:13px;border:1px solid #c3c2b7;background:#fcfcfb;color:#0b0b0b;border-radius:6px;padding:4px 10px;cursor:pointer}",
  ".controls button:hover{background:#f0efec}.controls button[aria-pressed=true]{background:#0b0b0b;color:#fff;border-color:#0b0b0b}",
  ".chart-title{font-weight:600;font-size:14px;margin:10px 0 2px}.legend{display:flex;flex-wrap:wrap;gap:14px;font-size:12px;color:#52514e;margin:2px 0 4px}",
  ".legend i{display:inline-block;width:14px;height:10px;border-radius:2px;margin-right:5px;vertical-align:-1px}.legend i.ln{height:3px;vertical-align:3px}",
  ".chart svg{display:block;width:100%;cursor:crosshair;touch-action:none;user-select:none;-webkit-user-select:none}.chart svg.dragging{cursor:grabbing}",
  ".hint{font-size:12px;color:#898781;margin-top:4px}",
  ".timing{display:grid;grid-template-columns:repeat(auto-fit,minmax(360px,1fr));gap:12px;margin:12px 0}.timing .game{margin:0}",
  ".tip{position:fixed;z-index:10;pointer-events:none;background:#fcfcfb;border:1px solid rgba(11,11,11,.12);border-radius:8px;box-shadow:0 4px 16px rgba(0,0,0,.12);",
  "padding:8px 10px;font-size:12px;line-height:1.5;color:#0b0b0b;max-width:340px;font-variant-numeric:tabular-nums;display:none}",
  ".tip b{font-weight:600}.tip .mut{color:#52514e}.tip .row{display:flex;justify-content:space-between;gap:12px}.tip i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:6px}",
  "details{margin:6px 0 18px}summary{cursor:pointer;color:#52514e;font-size:13px}",
  ".win{color:#1c5cab;font-weight:600}.loss{color:#c62f2f;font-weight:600}</style></head><body>",
  "<h1>Stakes-ladder simulations</h1>",
  sprintf("<p>%s simulated futures per scenario, moving up and down the stakes as the bankroll allows. Weeks assume %d–%d hours a week on that game alone (%s cash hands an hour, %.1f tournaments an hour). Generated %s.</p>",
          format(N_SIMS, big.mark = ","), HOURS_PER_WEEK[1], HOURS_PER_WEEK[2], CASH_HANDS_PER_HR, MTT_PER_HR, format(Sys.time(), "%Y-%m-%d %H:%M")),
  "<h2>How long it takes on your schedule</h2>",
  sprintf("<p>Every checkpoint below as calendar time: %d–%d hours a day, %d days a week, all of it on that one game (split your days between cash and tournaments and both stretch). The band runs from %d-hour days (top line, faster) to %d-hour days (bottom line).</p>",
          HOURS_PER_DAY[1], HOURS_PER_DAY[2], DAYS_PER_WEEK, HOURS_PER_DAY[2], HOURS_PER_DAY[1]),
  "<div class='timing' id='timing'></div>", html_table(timing_tbl),
  "<details><summary>Static image (for sharing)</summary><img src='timing.png'></details>",
  "<h2>Tournaments: $5–60, climbing from $5.50</h2>",
  sprintf("<p>Each entry is one of your %d real $5–60 results (cashier, bounties included), picked at random and scaled to the stake being played. Start %s; move up at %d buy-ins of the next stake (%s), drop back under %d of the current one.</p>",
          nrow(mtt), dollar(MTT$start), MTT$up, paste(MTT$levels$name, collapse = " → "), MTT$down),
  "<div class='game' id='game-mtt'></div>", html_table(mtt_sum, MTT$start),
  "<details><summary>Static images (for sharing)</summary><img src='mtt_bankroll.png'><img src='mtt_stakes.png'></details>",
  "<h2>Cash: online, climbing from 2¢/5¢</h2>",
  sprintf("<p>100-hand blocks with your spread (%.0f bb/100, from %s hands at 2¢/5¢ and below). The win rate drops %.1f bb/100 at each step up. Start %s; move up at %d buy-ins of the next stake (%s), drop back under %d.</p>",
          cash$sd_bb100, format(cash$hands, big.mark = ","), CASH$wr_drop, dollar(CASH$start), CASH$up, paste(CASH$levels$name, collapse = " → "), CASH$down),
  "<div class='game' id='game-cash'></div>", html_table(cash_sum, CASH$start),
  "<details><summary>Static images (for sharing)</summary><img src='cash_bankroll.png'><img src='cash_stakes.png'></details>",
  "<h2>How to read this</h2><ul>",
  "<li><b>The charts are interactive.</b> Hover for the values at any point, including the single run under your cursor ($ per tournament or per hand since today, and the stake it's playing). Scroll on a chart to zoom, drag to pan, double-click to reset; the buttons jump to your history, the next checkpoint or everything.</li>",
  "<li>Left of the dashed line is your real history: running total, and the stakes you actually played. Right of it, each simulated run starts a fresh ladder from today.</li>",
  "<li><b>Colors:</b> <span class='win'>▲ blue = winning</span>, <span class='loss'>▼ red = losing</span> (above or below $0 in the charts; above or below the starting bankroll in the tables). In the running-total charts every line and band takes the color of the side of $0 it's on, so a run turns red exactly where it falls below breakeven; line style says what it is (thick solid = your real results, dashed = middle run, thin = one run). Violet shades are stakes (darker = higher). Blue and red are a colorblind-safe pair, and the ▲▼ signs carry the same meaning without color.</li>",
  "<li><b>Middle</b> is the typical run; <b>bad run / good run</b> are the 1-in-20 ends. The spread between them is variance, not skill.</li>",
  "<li><b>Busted</b> means the bankroll fell below one buy-in at the lowest stake with no top-up. Topping up from income makes the real risk lower.</li>",
  "<li>The scenarios are \"what if\" versions of you. Your past doesn't settle which one is true: that's the point of watching the checkpoints.</li>",
  "</ul>",
  paste0("<script>window.LADDER_DATA = ", chart_json, ";</script>"),
  paste0("<script>", chart_js, "</script>"),
  "</body></html>")
writeLines(html, file.path(OUT, "ladder_report.html"), useBytes = FALSE)
cat("written:", file.path(OUT, "ladder_report.html"), "\n")
