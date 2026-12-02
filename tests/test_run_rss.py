import asyncio
import os

from core.tools_builtin.run import _group_rss_kb, _sum_rss


def test_bsd_rows_sum_by_pgid_only():
    out = "10 10 100\n11 10 50\n12 99 999\n"
    assert _sum_rss(out, 10, "") == 150


def test_linux_rows_count_setsid_descendants_in_the_sandbox_pidns():
    # 10 = bwrap (host ns 1), 11 = sandbox init (ns 7, same pgid), 12 = setsid child in ns 7 with its own pgid
    out = "10 10 1 100\n11 10 7 50\n12 12 7 400\n13 13 1 999\n14 14 8 777\n"
    assert _sum_rss(out, 10, "1") == 550


def test_linux_never_counts_the_bots_own_namespace():
    out = "10 10 1 100\n13 13 1 999\n"
    assert _sum_rss(out, 10, "1") == 100


def test_real_ps_returns_this_process_group():
    assert asyncio.run(_group_rss_kb(os.getpgid(0))) > 0
