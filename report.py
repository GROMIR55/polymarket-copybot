#!/usr/bin/env python3
"""Консольная сводка по copybot.db."""
import core


def row(label, m):
    return (f"{label:<18}{m['invested']:>9.0f}{m['realized']:>+10.2f}{m['unrealized']:>+10.2f}"
            f"{m['roi']:>+8.1f}{m['winrate']:>7.0f}{m['open']:>7}{m['closed']:>7}{m['avg_lag']:>8.1f}")


def main():
    core.refresh_mtm()
    s = core.compute_stats()
    print(f"Режим: {s['mode']} (СИМУЛЯЦИЯ)")
    hdr = f"{'':<18}{'Вложено$':>9}{'Реализ.$':>10}{'Нереал.$':>10}{'ROI%':>8}{'Win%':>7}{'Откр.':>7}{'Закр.':>7}{'Лаг,с':>8}"
    print(hdr)
    for k in ("all", "core", "watch"):
        print(row(k, s["totals"][k]))
    print("\nПо трейдерам:\n" + hdr)
    for t in s["traders"]:
        print(row(f"{t['name']} ({t['group']})", t))
    print(f"\nОткрытые позиции ({len(s['open'])}):")
    for p in s["open"]:
        u = p["unrealized"]
        print(f"  {p['trader']:<10} {p['outcome'][:12]:<12} вход {p['entry_price']:.3f} bid {p['bid'] if p['bid'] is not None else '—'} "
              f"нереал {u if u is None else format(u, '+.2f')}  {p['title'][:60]}")
    print(f"\nПоследние закрытые ({min(len(s['closed']), 10)}):")
    for p in s["closed"][:10]:
        print(f"  {p['trader']:<10} {p['outcome'][:12]:<12} {p['entry_price']:.3f}->{p['exit_price']:.3f} PnL {p['pnl']:+.2f} {p['close_reason']}  {p['title'][:50]}")
    print(f"\nПоследние пропуски ({min(len(s['skips']), 10)}):")
    for k in s["skips"][:10]:
        print(f"  {k['trader']:<10} {k['reason']}  {k['title'][:50]}")


if __name__ == "__main__":
    main()
