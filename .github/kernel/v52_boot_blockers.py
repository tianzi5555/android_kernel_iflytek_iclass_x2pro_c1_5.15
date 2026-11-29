#!/usr/bin/env python3
"""v52: two blockers that have to go before Android can boot.

(1) sysdump_early_init() panics at 0.142 s.

    With no "sysdumpinfo-mem" node the v50 patch makes
    get_sprd_sysdump_info_paddr() return 0, sysdump_info_init() then returns
    -1 and only prints "sysdump_info init failed!!!" - the function keeps
    going into minidump_info_init() / last_kmsg_init() /
    update_vmcoreinfo_data(), and the last one dereferences
    sprd_sysdump_info == NULL:

        sysdump: sprd_sysdump_info is NULL!
        Unable to handle kernel NULL pointer dereference at 0x158
        pc : sysdump_early_init+0x114/0x414
        Kernel panic - not syncing: Oops: Fatal exception

    That is the 0.142 s panic of the v50b kernel (serial logs 022/024).
    Nothing below can work without the reserved region, so bail out there.

(2) one broken DAI link aborts the whole sound card.

    Every component on this board probes fine and v47 already removed the
    agdsp_access_enable() gate in asoc_sprd_register_card(), yet the log
    still says

        [ASoC:BOARD] asoc_sprd_register_card: agdsp_access_enable failed(-517),
                    registering card anyway
        ASoC: can't create pcm FE_ST_TEST_CODEC :-22
        ALSA device list: No soundcards found.

    snd_soc_add_pcm_runtime() returns the soc_new_pcm() error, so
    snd_soc_bind_card() jumps to soc_cleanup_card_resources() and the whole
    card is torn down because of ONE test link the vendor table carries.
    Without a card there is no /proc/asound and no /dev/snd, the vendor
    audio HAL (which finds the card only through /proc/asound/cards and
    wants the name "sprdphone-sc2730") cannot open the mixer, audioserver
    dies with SIGSEGV every ~3.7 s, SystemServer stays in StartAudioService
    waiting for media.audio_policy and boot_completed is never set.

    Keep the card: warn and drop just that link's PCM.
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


def fix_sysdump_early_init(root: Path):
    p = root / "drivers/unisoc_platform/sysdump/unisoc_sysdump.c"
    replace_once(
        p,
        b"""\tret = sysdump_info_init();
\tif (ret)
\t\tpr_emerg("sysdump_info init failed!!!\\n");

\tminidump_info_init();""",
        b"""\tret = sysdump_info_init();
\tif (ret) {
\t\t/*
\t\t * UD710v52: without the reserved region there is nothing to fill
\t\t * in, and update_vmcoreinfo_data() below dereferences
\t\t * sprd_sysdump_info == NULL -> 0.14 s kernel panic.  Stop here.
\t\t */
\t\tpr_emerg("sysdump_info init failed, skipping minidump/last_kmsg/vmcoreinfo (UD710v52)\\n");
\t\treturn 0;
\t}

\tminidump_info_init();""",
        "unisoc_sysdump.c: bail out when sysdump_info_init fails",
    )


def fix_minidump_save_noop(root: Path):
    p = root / "drivers/unisoc_platform/sysdump/unisoc_sysdump.c"
    ok = replace_once(
        p,
        b"""\tif (!sprd_sysdump_info) {
\t\tpr_err("sprd_sysdump_info is NULL!\\n");
\t\treturn -1;
\t}""",
        b"""\tif (!sprd_sysdump_info) {
\t\t/*
\t\t * UD710v59: sysdump_early_init() above bails out when
\t\t * sysdumpinfo-mem is absent, leaving sprd_sysdump_info NULL.
\t\t * Returning -1 here makes sc27xx-pmic, sprd-adi and sprd_wdt_fiq
\t\t * fail probe (-1) -> no regulators -> eMMC vanishes.
\t\t * Treat minidump registration as a benign no-op when disabled.
\t\t */
\t\tpr_warn_once("UD710v59: sysdump disabled, ignoring minidump_save_extend_information(%s)\\n",
\t\t\t     name);
\t\treturn 0;
\t}""",
        "unisoc_sysdump.c: minidump_save_extend_information no-op when sysdump disabled (v59)",
    )
    if not ok:
        raise SystemExit("!! fix_minidump_save_noop failed")


def fix_soc_new_pcm_nonfatal(root: Path):
    p = root / "sound/soc/soc-core.c"
    replace_once(
        p,
        b"""\t/* create the pcm */
\tret = soc_new_pcm(rtd, num);
\tif (ret < 0) {
\t\tdev_err(card->dev, "ASoC: can't create pcm %s :%d\\n",
\t\t\tdai_link->stream_name, ret);
\t\treturn ret;
\t}

\treturn snd_soc_pcm_dai_new(rtd);""",
        b"""\t/* create the pcm */
\tret = soc_new_pcm(rtd, num);
\tif (ret < 0) {
\t\t/*
\t\t * UD710v52: one unusable DAI link used to abort the whole card
\t\t * (snd_soc_bind_card -> soc_cleanup_card_resources), which is how
\t\t * this board ended up with "ALSA device list: No soundcards
\t\t * found." although every component had probed fine - the vendor
\t\t * table carries a test link (FE_ST_TEST_CODEC) whose PCM cannot
\t\t * be created.  Keep the card, drop only that link's PCM.
\t\t */
\t\tdev_warn(card->dev,
\t\t\t "UD710v52: can't create pcm %s :%d, keeping the card alive\\n",
\t\t\tdai_link->stream_name, ret);
\t\treturn 0;
\t}

\treturn snd_soc_pcm_dai_new(rtd);""",
        "soc-core.c: a failing DAI link must not kill the card",
    )


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    fix_sysdump_early_init(root)
    fix_minidump_save_noop(root)
    # v54: fix_soc_new_pcm_nonfatal() is deliberately NOT called any more.
    # It does register the card (serial log_026 shows
    # "ALSA device list: #0: sprdphone-sc2730" at 17.85 s, the first time
    # ever), but 0.6 s later the whole machine goes silent for 48 s right
    # after "[ASoC:POWER] Probe 1 / config register variables failed!" and
    # init never reaches its second stage, while on v47 (no card) the same
    # audio-power probes finish at 1.3-8.2 s with "Register VREG/VB/BG
    # Success!".  So the card registration pushes the audio regulator path
    # into a deadlock; keep the card change out until that is understood.
    print("v52 boot-blockers done (card registration hunk disabled)")


if __name__ == "__main__":
    main()
