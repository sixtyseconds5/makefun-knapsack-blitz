import os
from bisect import bisect_right
from itertools import accumulate

_cache = {}


def _lanes(count, lane):
    key = (count, lane)
    got = _cache.get(key)
    if got is None:
        pat = b"\x01" + b"\x00" * (lane // 8 - 1)
        ones = int.from_bytes(pat * count, "little")
        got = (ones, ones << (lane - 1), (1 << (lane * count)) - 1)
        _cache[key] = got
    return got


def _lane_for(limit):
    # smallest multiple-of-8 lane with limit < 2^(lane-1)
    lane = 16
    while limit >= (1 << (lane - 1)):
        lane += 8
    return lane


def _cap_dp(ws, vs, W, sum_v):
    lane = _lane_for(sum_v + 1)
    ones, high, full = _lanes(W + 1, lane)
    dp = 0
    sh = lane - 1
    for w, v in zip(ws, vs):
        cand = ((dp + v * ones) << (w * lane)) & full
        t = (dp | high) - cand
        ge = t & high
        mask = ge | (ge - (ge >> sh))
        dp = cand ^ ((dp ^ cand) & mask)
    return (dp >> (W * lane)) & ((1 << lane) - 1)


def _val_dp(ws, vs, W, sum_v):
    lane = _lane_for(2 * W + 2)
    ones, high, full = _lanes(sum_v + 1, lane)
    inf = W + 1
    dp = inf * ones - inf  # lane 0 = 0, rest INF
    sh = lane - 1
    low_inf = {}
    for w, v in zip(ws, vs):
        cand = ((dp + w * ones) << (v * lane)) & full
        li = low_inf.get(v)
        if li is None:
            li = inf * ones & ((1 << (v * lane)) - 1)
            low_inf[v] = li
        cand |= li
        t = (cand | high) - dp
        ge = t & high
        mask = ge | (ge - (ge >> sh))
        dp = cand ^ ((dp ^ cand) & mask)
    # highest value lane whose weight <= W
    raw = dp.to_bytes((lane // 8) * (sum_v + 1), "little")
    step = lane // 8
    best = 0
    for val in range(sum_v + 1):
        if int.from_bytes(raw[val * step:(val + 1) * step], "little") <= W:
            best = val
    return best


def _mitm(ws, vs, W):
    n = len(ws)
    h = n // 2
    bits = max(1, sum(vs).bit_length())
    mask = (1 << bits) - 1

    def gen(gws, gvs):
        subs = [0]
        for w, v in zip(gws, gvs):
            code = (w << bits) | v
            subs += [x + code for x in subs]
        return subs

    left = gen(ws[:h], vs[:h])
    right = [x for x in gen(ws[h:], vs[h:]) if (x >> bits) <= W]
    right.sort()
    rw = []
    rv = []
    best_v = -1
    for x in right:
        v = x & mask
        if v > best_v:
            rw.append(x >> bits)
            rv.append(v)
            best_v = v
    best = 0
    for x in left:
        w = x >> bits
        if w > W:
            continue
        tot = (x & mask) + rv[bisect_right(rw, W - w) - 1]
        if tot > best:
            best = tot
    return best


def _bnb_raw(ws, vs, W, budget, presorted=False):
    """Branch and bound in density order. Returns answer or None if budget out."""
    # presorted: caller guarantees ws/vs already in descending density
    # order (a subsequence of a density-sorted list, as _bnb's core is)
    items = list(zip(ws, vs)) if presorted else sorted(
        zip(ws, vs), key=lambda p: p[1] / p[0], reverse=True)
    n = len(items)
    sw, sv = map(list, zip(*items)) if items else ([], [])
    pw = [0, *accumulate(sw)]
    pv = [0, *accumulate(sv)]
    # greedy incumbent
    room = W
    best = 0
    for w, v in items:
        if w <= room:
            room -= w
            best += v
    nodes = 0
    stack = [(0, W, 0)]
    pop = stack.pop
    append = stack.append
    br = bisect_right
    while stack:
        i, room, val = pop()
        if val > best:
            best = val
        if i >= n:
            continue
        nodes += 1
        if nodes > budget:
            return None
        # fractional bound from i
        pwi = pw[i]
        j = br(pw, pwi + room, i + 1, n + 1) - 1
        bound = val + (pv[j] - pv[i])
        if j < n:
            rem = room - (pw[j] - pwi)
            bound += rem * sv[j] // sw[j]
        if bound <= best:
            continue
        w = sw[i]
        v = sv[i]
        append((i + 1, room, val))
        if w <= room:
            append((i + 1, room - w, val + v))
    return best


def _bnb(ws, vs, W, budget):
    """Core reduction (fix items whose reduced cost beats the LP gap),
    then branch and bound on the remaining core."""
    items = sorted(zip(ws, vs), key=lambda p: p[1] / p[0], reverse=True)
    n = len(items)
    if n < 40:
        return _bnb_raw(ws, vs, W, budget)
    sw, sv = map(list, zip(*items)) if items else ([], [])
    pw = [0, *accumulate(sw)]
    pv = [0, *accumulate(sv)]
    room = W
    best = 0
    for w, v in items:
        if w <= room:
            room -= w
            best += v
    b = bisect_right(pw, W) - 1
    if b >= n:
        return pv[n]
    rem = W - pw[b]
    ub = pv[b] + rem * sv[b] / sw[b]
    db = sv[b] / sw[b]
    # float margin: only fix an item when the penalty beats the gap by
    # more than any float rounding in ub / penalty could explain
    limit = (ub - best) + 2.0 + ub * 1e-12
    core_w = []
    core_v = []
    base_v = 0
    base_w = 0
    for i in range(n):
        w = sw[i]
        v = sv[i]
        if i < b:
            if v - db * w > limit:
                base_v += v
                base_w += w
            else:
                core_w.append(w)
                core_v.append(v)
        elif i == b:
            core_w.append(w)
            core_v.append(v)
        elif db * w - v <= limit:
            core_w.append(w)
            core_v.append(v)
    if len(core_w) == n:
        return _bnb_raw(ws, vs, W, budget)
    ans = _bnb_raw(core_w, core_v, W - base_w, budget, presorted=True)
    if ans is None:
        return None
    return base_v + ans


def _solve_case(ws, vs, W):
    if sum(ws) <= W:
        return sum(vs)
    # filter
    fws = []
    fvs = []
    sum_w = 0
    sum_v = 0
    base = 0
    for w, v in zip(ws, vs):
        if v == 0 or w > W:
            continue
        if w == 0:
            base += v
            continue
        fws.append(w)
        fvs.append(v)
        sum_w += w
        sum_v += v
    if not fws:
        return base
    if sum_w <= W:
        return base + sum_v
    n = len(fws)
    # prune by weight group when many items share small capacities:
    # for weight w at most W//w items can be taken, keep the most valuable
    if n > 600 and W <= 2000:
        groups = {}
        for w, v in zip(fws, fvs):
            g = groups.get(w)
            if g is None:
                groups[w] = [v]
            else:
                g.append(v)
        fws = []
        fvs = []
        for w, g in groups.items():
            k = W // w
            if len(g) > k:
                g.sort(reverse=True)
                del g[k:]
            fws.extend([w] * len(g))
            fvs.extend(g)
        n = len(fws)
        sum_v = sum(fvs)
    cap_cost = n * (W + 1)
    val_cost = n * (sum_v + 1)
    if cap_cost <= 3000 and cap_cost <= val_cost:
        return base + _cap_dp(fws, fvs, W, sum_v)
    if val_cost <= 3000:
        return base + _val_dp(fws, fvs, W, sum_v)
    # branch and bound first when it is likely to collapse the search:
    # few items fit, or n is moderate with varied densities
    if n <= 34:
        # density spread check for the correlated case
        dens = [v / w for w, v in zip(fws, fvs)]
        if max(dens) > 1.05 * min(dens):
            ans = _bnb(fws, fvs, W, 60000)
            if ans is not None:
                return base + ans
        return base + _mitm(fws, fvs, W)
    if cap_cost <= 2000000 or val_cost <= 2000000:
        # B&B collapses most random instances; budget caps the waste
        ans = _bnb(fws, fvs, W, 12000)
        if ans is not None:
            return base + ans
        if cap_cost <= val_cost:
            return base + _cap_dp(fws, fvs, W, sum_v)
        return base + _val_dp(fws, fvs, W, sum_v)
    # neither DP bound: B&B, then MITM if small enough, else cap DP anyway
    ans = _bnb(fws, fvs, W, 200000)
    if ans is not None:
        return base + ans
    if n <= 40:
        return base + _mitm(fws, fvs, W)
    return base + _cap_dp(fws, fvs, W, sum_v)


def solve(data):
    nums = list(map(int, data.split()))
    if not nums:
        return ""
    t = nums[0]
    pos = 1
    out = []
    for _ in range(t):
        n = nums[pos]
        W = nums[pos + 1]
        pos += 2
        seg = nums[pos:pos + 2 * n]
        pos += 2 * n
        out.append(str(_solve_case(seg[0::2], seg[1::2], W)))
    return "\n".join(out) + "\n"


def main():
    names = os.listdir("/input")
    name = names[0]
    with open("/input/" + name, "rb") as fh:
        data = fh.read()
    result = solve(data)
    out_name = name[:-3] + ".out" if name.endswith(".in") else name + ".out"
    with open("/output/" + out_name, "w") as fh:
        fh.write(result)


if __name__ == "__main__":
    main()
