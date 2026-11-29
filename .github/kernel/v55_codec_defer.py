#!/usr/bin/env python3
"""v55: restore the vendor 4.14 semantics for a deferred codec.

The flat 4.14 tree handles exactly one error from
asoc_sprd_card_sub_parse_of() - -ENOENT means "this FE has no codec at all,
use the dummy" - and lets every other error bubble up, so -EPROBE_DEFER
simply makes the machine driver probe again later, when the codec really is
there.

The 5.15 port grew an extra branch:

        } else if (-EPROBE_DEFER == ret) {
                pr_info("%s: codec deferred, using dummy codec.\\n", __func__);
                dai_link->codecs->dai_name = "snd-soc-dummy-dai";
                dai_link->codecs->name = "snd-soc-dummy";
                of_node_put(dai_link->codecs->of_node);
                dai_link->codecs->of_node = NULL;
                ret = 0;
        }

which turns "the codec is not up yet" into "the card is complete".  The
result on this board (serial log_026): the card shows up at 17.85 s

        ALSA device list:
          #0: sprdphone-sc2730

with a delayed-codec DAI link pointing at snd-soc-dummy while the real
sc2730 component was never probed, and 0.6 s later

        [ASoC:POWER] Probe 1
        ERR: [sprd_audio_power_config_reg_vars] this node has no pdev?!
        sprd_audio_power_probe: config register variables failed!

followed by 48 s of total dmesg silence - the deferred-probe workqueue is
now chasing a regulator/codec chain that can never complete, and
kernel_init sits in wait_for_device_probe().

Dropping the branch restores 4.14 behaviour: dai_link->codecs->dai_name is
left NULL, the check right below jumps to dai_link_of_err and the caller
gets the original -EPROBE_DEFER back, so the machine driver is retried
instead of being lied to.
"""
import sys
from pathlib import Path


def replace_once(path: Path, old: bytes, new: bytes, label: str) -> bool:
    if not path.is_file():
        print(f"[MISS] {label} ({path})")
        return False
    src = path.read_bytes()
    if new in src:
        print(f"[SKIP] {label} already applied")
        return True
    if src.count(old) != 1:
        print(f"[WARN] {label}: pattern count = {src.count(old)}")
        return False
    path.write_bytes(src.replace(old, new, 1))
    print(f"[OK] {label}")
    return True


def restore_defer_semantics(root: Path):
    p = root / "sound/soc/sprd/roc1/sprd-asoc-card-utils.c"
    replace_once(
        p,
        b"""\t\t} else if (-EPROBE_DEFER == ret) {
\t\t\t/* codec driver not available, use dummy directly */
\t\t\tpr_info("%s: codec deferred, using dummy codec.\\n",
\t\t\t     __func__);
\t\t\tdai_link->codecs->dai_name = "snd-soc-dummy-dai";
\t\t\tdai_link->codecs->name = "snd-soc-dummy";
\t\t\tof_node_put(dai_link->codecs->of_node);
\t\t\tdai_link->codecs->of_node = NULL;
\t\t\tret = 0;
\t\t}""",
        b"""\t\t}
\t\t/*
\t\t * UD710v55: the vendor 4.14 tree only substitutes the dummy for
\t\t * -ENOENT and lets every other error bubble up, so -EPROBE_DEFER
\t\t * makes the machine driver retry later when the codec really is
\t\t * registered.  The 5.15 port added an "-EPROBE_DEFER -> dummy"
\t\t * branch here which reported a complete card while the real
\t\t * sc2730 component was never probed; the deferred-probe workqueue
\t\t * then chased an impossible regulator/codec chain and the whole
\t\t * machine went silent for 48 s right after "ALSA device list:
\t\t * #0: sprdphone-sc2730".  Do not swallow the deferral.
\t\t */""",
        "sprd-asoc-card-utils.c: do not turn -EPROBE_DEFER into a dummy codec",
    )


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    restore_defer_semantics(root)
    print("v55 codec-defer semantics done")


if __name__ == "__main__":
    main()
