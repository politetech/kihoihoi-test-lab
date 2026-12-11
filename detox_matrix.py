"""Emulator configuration matrix for the private Android Detox run.

Fifteen configurations: Android 12-16 (API 31, 33, 34, 35, 36) x three device tiers. Every tier is
a stock AVD hardware profile with the RAM and cores set here. Cores stay at most 3: the emulator's
software GPU renders on host threads, and a 4-core guest on the 4-vCPU runner left system apps not
responding right after boot (run 48720886488). No low-end tier on purpose.

  mid     4 GB RAM, 1080 x 2400 (pixel_6),     2 cores
  good    6 GB RAM, 1080 x 2400 (pixel_7),     3 cores
  strong  8 GB RAM, 1440 x 3120 (pixel_7_pro), 3 cores

The three chat locales are spread as a Latin square, locale = LOCALES[(api index + tier index) % 3],
so every API level and every tier sees each locale and each locale gets five configurations.

Which configurations a run uses:
  full       all 15 (nightly)
  subset     3 representative ones, one per locale, tier and API band (after a Staging build)
  reference  1 (API 35, mid, en-GB), a quick check

Only MATRIX_CASES span the chosen configurations; every other case (onboarding, chat, inventory,
outfit) runs on the 3 subset configurations in full and subset mode, and on the reference
configuration in reference mode. A nightly run is therefore 15 + 4 x 3 = 27 shards. Each shard
gets a scenario seed: the run seed plus the configuration's fixed ordinal, so one run seed
reproduces the scenario of every configuration.

  python3 detox_matrix.py --mode full --cases "chat-conversation onboarding" --seed 1234
"""
import argparse
import json
import re
import sys

APIS = (31, 33, 34, 35, 36)
ANDROID = {31: '12', 33: '13', 34: '14', 35: '15', 36: '16'}
TIERS = (
    ('mid', {'profile': 'pixel_6', 'ram_mb': 4096, 'cores': 2, 'screen': '1080x2400'}),
    ('good', {'profile': 'pixel_7', 'ram_mb': 6144, 'cores': 3, 'screen': '1080x2400'}),
    ('strong', {'profile': 'pixel_7_pro', 'ram_mb': 8192, 'cores': 3, 'screen': '1440x3120'}),
)
LOCALES = ('en-GB', 'ja-JP', 'en-US')
SUBSET = ('a31-good-ja-jp', 'a34-mid-en-us', 'a36-strong-en-gb')
REFERENCE = 'a35-mid-en-gb'
MATRIX_CASES = ('chat-conversation',)
MODES = ('full', 'subset', 'reference')
CASE_RE = r'[a-z][a-z-]{0,39}'
CONFIG_RE = r'a[0-9]{2}-(mid|good|strong)-[a-z]{2}-[a-z]{2}'
SEED_MAX = 1_000_000


def configs():
    out = []
    for ai, api in enumerate(APIS):
        for ti, (tier, hw) in enumerate(TIERS):
            locale = LOCALES[(ai + ti) % len(LOCALES)]
            cid = f'a{api}-{tier}-{locale.lower()}'
            out.append(dict(hw, id=cid, ordinal=len(out), api=api, android=ANDROID[api], tier=tier, locale=locale))
    return out


def pick(mode):
    all_configs = configs()
    if mode == 'full':
        return all_configs
    wanted = SUBSET if mode == 'subset' else (REFERENCE,)
    return [c for c in all_configs if c['id'] in wanted]


def plan(mode, cases, seed):
    """Matrix entries, one shard each: matrix cases on every picked config, the rest on the subset
    (full, subset) or the reference (reference mode)."""
    if mode not in MODES:
        raise ValueError('invalid mode')
    names = list(dict.fromkeys(cases))
    if not names or any(not re.fullmatch(CASE_RE, n) for n in names):
        raise ValueError('invalid case name')
    seed = int(seed) % SEED_MAX
    single = pick('reference' if mode == 'reference' else 'subset')
    shards = []
    for name in names:
        for c in pick(mode) if name in MATRIX_CASES else single:
            shards.append(dict(c, case=name, shard=f'{name}--{c["id"]}', seed=(seed + c['ordinal']) % SEED_MAX))
    return shards


def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument('--mode', required=True, choices=MODES)
    p.add_argument('--cases', required=True)
    p.add_argument('--seed', required=True)
    a = p.parse_args(argv)
    if not re.fullmatch(r'[0-9]{1,15}', a.seed):
        raise SystemExit('invalid seed')
    try:
        shards = plan(a.mode, a.cases.split(), int(a.seed))
    except ValueError as e:
        raise SystemExit(str(e))
    print(json.dumps(shards, separators=(',', ':')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
