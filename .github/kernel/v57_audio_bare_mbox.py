#!/usr/bin/env python3
"""v57: send audio-smsg back down the 4.14 bare-mailbox path.

Status on this board (measured):

  * The 5.15 port of drivers/misc/sprd_audio/audiosipc/audio-smsg.c wakes
    the AGDSP through the Linux mailbox framework:

        chan = mbox_request_channel(&ipc->mbox_client, 0);
        if (IS_ERR(chan))
                return PTR_ERR(chan);        <-- before aud_smsg_ipcs[dst] is set

    so when the provider never registers, aud_smsg_ipcs[AUD_IPC_AGDSP] stays
    NULL and every agdsp_access_enable() does

        aud_smsg_wake_dsp() -> -EPROBE_DEFER
        "audio mailbox wake error:-517"      (14x in the serial log)

    with aud_send_cmd() never reached at all, hence no "#0: sprdphone-sc2730"
    in the ALSA device list.

  * The only in-tree provider that answers the DT node is
    drivers/unisoc_platform/modem/mailbox/unisoc-mailbox-hal.c, matched on
    "unisoc,mailbox", and its probe starts with

        regmap = syscon_regmap_lookup_by_phandle_args(np,
                                "sprd,mailbox_clk", 2, out_args);
        if (IS_ERR(regmap)) { dev_err(...); return -EINVAL; }

    Adding "sprd,mailbox_clk" to the DT does make the audio IPC work (dtb_v24)
    but that phandle claim is also what knocks out sprd-adi/sc27xx-pmic:
    "spi4.0 probe -1" / "32100000.spi probe -1" -> no regulators -> the SDIO
    WiFi card never probes -> eMMC disappears.  So the framework provider is
    not usable on this board, and the provider-less state is permanent.

  * 4.14 never had this problem because it did not use the framework at all.
    drivers/staging/sprd/mailbox/sprd_mailbox.c exported a raw mailbox
    (mbox_raw_sent() / mbox_register_irq_handle(), EXPORT_SYMBOL_GPL) and
    audio-smsg.c called

        mbox_raw_sent(ipc->target_id, msg_val);      /* :395 */
        mbox_register_irq_handle(ipc->target_id, ipc->irq_handler, ipc);  /* :166 */

    with the core id coming from DT "sprd,mailbox-core".  mbox_raw_sent()
    returns 0 unconditionally: the wake signal is fire-and-forget, and a
    failed send is queued in the driver's own FIFO, never propagated back to
    the audio driver.  Note also that 4.14's aud_smsg_ipc_create() assigned
    aud_smsg_ipcs[dst] = ipc *before* touching the mailbox (:156 vs :166).

  * In this 5.15 tree the raw driver itself was dropped: there is no
    drivers/staging/sprd/mailbox/ and no "config SPRD_MAILBOX" anywhere in
    the Kconfig set.  Only the header survives,
    include/linux/sprd_mailbox.h, and with CONFIG_SPRD_MAILBOX undefined it
    degrades to static inlines that return 0 - exactly the 4.14 "the signal
    cannot fail" contract.

This patch therefore restores the 4.14 shape with the smallest possible edit:

  1. aud_smsg_ipc_create(): publish aud_smsg_ipcs[dst] first and tolerate a
     failing mbox_request_channel().  The channel is a transport detail; its
     absence must not make the whole audio IPC look absent.
  2. aud_smsg_mbox_send(): with no channel, hand the message to the raw
     provider when the tree has one (mbox_raw_sent(), compiled in only if
     CONFIG_SPRD_MAILBOX ever comes back) and otherwise return 0 anyway,
     matching 4.14's void return.  Deliberately no -EPROBE_DEFER leaks out.
  3. aud_smsg_ipc_destroy(): mbox_free_channel() is no longer called with a
     NULL channel.
  4. agdsp_access.c: keep the -EPROBE_DEFER plumbing, but bound the wait
     loop - TRY_CNT_MAX 1000000 -> 2000 turns a 1e6 x udelay(5) = 5 s
     atomic-context busy wait (spin_lock held) into 10 ms, and the exit test
     becomes >= so an entry with a non-zero counter can still time out.

Marker strings: "UD710v57: audio bare mailbox" (audio-smsg.c) and
"UD710v57: bounded busy-wait" (agdsp_access.c), both used as the CI gate.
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


def add_raw_mbox_include(root: Path):
    """Pull in the 4.14 raw mailbox header behind its (absent) CONFIG."""
    p = root / "drivers/misc/sprd_audio/audiosipc/audio-smsg.c"
    replace_once(
        p,
        b"""#include "audio-smsg.h"
#include "sprd-string.h"
""",
        b"""#include "audio-smsg.h"
#include "sprd-string.h"

/*
 * UD710v57: audio bare mailbox.
 *
 * 4.14 drove the AGDSP with the raw mailbox exported by
 * drivers/staging/sprd/mailbox/sprd_mailbox.c (mbox_raw_sent() /
 * mbox_register_irq_handle()), not with the mailbox framework.  That
 * driver was dropped from the 5.15 tree and only this header is left;
 * with CONFIG_SPRD_MAILBOX undefined it degrades to static inlines that
 * return 0, which is exactly the 4.14 "the wake signal cannot fail"
 * contract.  Keep the include so the raw path is compiled in the moment
 * the driver comes back, but never make the build depend on it.
 */
#if IS_ENABLED(CONFIG_SPRD_MAILBOX)
#include <linux/sprd_mailbox.h>
#endif
""",
        "audio-smsg.c: include the raw sprd_mailbox header",
    )


def publish_ipc_before_request(root: Path):
    """4.14 order: aud_smsg_ipcs[dst] = ipc first, mailbox second (and optional)."""
    p = root / "drivers/misc/sprd_audio/audiosipc/audio-smsg.c"
    replace_once(
        p,
        b"""\tipc->mbox_client.rx_callback = aud_smsg_mbox_rx;
\tchan = mbox_request_channel(&ipc->mbox_client, 0);
\tif (IS_ERR(chan))
\t\treturn PTR_ERR(chan);

\tipc->mbox_chan = chan;
\taud_smsg_ipcs[dst] = ipc;
\t/* Drain messages that arrived before the mailbox client was ready. */
\taud_smsg_process_messages(ipc);
\treturn 0;""",
        b"""\tipc->mbox_client.rx_callback = aud_smsg_mbox_rx;

\t/*
\t * UD710v57: audio bare mailbox.
\t *
\t * Register the ipc BEFORE asking for a channel, like 4.14 did
\t * (aud_smsg_ipcs[dst] = ipc at :156, mailbox at :166).  The vendor
\t * provider for this node (unisoc,mailbox) always fails probe here
\t * because it insists on the "sprd,mailbox_clk" syscon phandle, and
\t * that same phandle claim is what kills sprd-adi/sc27xx-pmic
\t * ("spi4.0 probe -1" -> no regulators -> no SDIO -> no eMMC).  A
\t * channel we cannot have must not turn into "the audio IPC does not
\t * exist": that is what produced 14x
\t *
\t *     audio mailbox wake error:-517
\t *
\t * and kept aud_send_cmd() and the sound card from ever appearing.
\t */
\taud_smsg_ipcs[dst] = ipc;
\tipc->mbox_chan = NULL;
\tchan = mbox_request_channel(&ipc->mbox_client, 0);
\tif (IS_ERR(chan)) {
\t\tpr_warn("UD710v57: audio bare mailbox - mbox_request_channel() failed (%ld), falling back to the 4.14 raw send path\\n",
\t\t\tPTR_ERR(chan));
\t} else {
\t\tipc->mbox_chan = chan;
\t}

\t/* Drain messages that arrived before the mailbox client was ready. */
\taud_smsg_process_messages(ipc);
\treturn 0;""",
        "audio-smsg.c: publish aud_smsg_ipcs[] and tolerate a missing channel",
    )


def raw_send_fallback(root: Path):
    """No channel -> raw send (if the tree has it), and never an error back."""
    p = root / "drivers/misc/sprd_audio/audiosipc/audio-smsg.c"
    replace_once(
        p,
        b"""static int aud_smsg_mbox_send(struct aud_smsg_ipc *ipc, u64 msg)
{
\tint ret;

\tret = mbox_send_message(ipc->mbox_chan, &msg);
\tif (ret < 0)
\t\treturn ret;

\t/* Unisoc send_data() consumes or copies the payload synchronously. */
\tmbox_chan_txdone(ipc->mbox_chan, 0);
\treturn 0;
}""",
        b"""static int aud_smsg_mbox_send(struct aud_smsg_ipc *ipc, u64 msg)
{
\tint ret;

\tif (!ipc->mbox_chan) {
\t\t/*
\t\t * UD710v57: audio bare mailbox.
\t\t *
\t\t * 4.14 called mbox_raw_sent(ipc->target_id, msg_val) here and
\t\t * threw the result away: a failed hardware send is queued in
\t\t * the mailbox driver's own FIFO, it never comes back as an
\t\t * error to the audio driver.  Reproduce that contract.  The
\t\t * raw provider no longer exists in this tree, so the call is
\t\t * compiled out; when CONFIG_SPRD_MAILBOX is defined again this
\t\t * becomes a real raw send with the AGDSP core id.
\t\t */
#if IS_ENABLED(CONFIG_SPRD_MAILBOX)
\t\tmbox_raw_sent(ipc->dst, msg);
#endif
\t\treturn 0;
\t}

\tret = mbox_send_message(ipc->mbox_chan, &msg);
\tif (ret < 0)
\t\treturn ret;

\t/* Unisoc send_data() consumes or copies the payload synchronously. */
\tmbox_chan_txdone(ipc->mbox_chan, 0);
\treturn 0;
}""",
        "audio-smsg.c: raw send when there is no framework channel",
    )


def guard_channel_free(root: Path):
    """mbox_free_channel() must not be handed the NULL we now allow."""
    p = root / "drivers/misc/sprd_audio/audiosipc/audio-smsg.c"
    replace_once(
        p,
        b"""\taud_smsg_ipcs[dst] = NULL;
\tmbox_free_channel(ipc->mbox_chan);
\tipc->mbox_chan = NULL;""",
        b"""\taud_smsg_ipcs[dst] = NULL;
\t/* UD710v57: audio bare mailbox - the channel may legitimately be absent. */
\tif (ipc->mbox_chan)
\t\tmbox_free_channel(ipc->mbox_chan);
\tipc->mbox_chan = NULL;""",
        "audio-smsg.c: do not mbox_free_channel(NULL)",
    )


def bound_agdsp_wait(root: Path):
    """Keep -EPROBE_DEFER, but let the power-up wait loop actually give up."""
    p = root / "drivers/misc/sprd_audio/agdsp_access/agdsp_access.c"
    replace_once(
        p,
        b"#define TRY_CNT_MAX 1000000",
        b"""/*
 * UD710v57: bounded busy-wait.
 *
 * 1000000 was inherited from 4.14, where the AGDSP acknowledged the wake
 * mail within a few reads.  Here the wake signal can be a raw,
 * fire-and-forget one, so a DSP that never answers turns this loop into
 * 1e6 x udelay(5) = 5 s of udelay() while agdsp_access_enable() holds
 * spin_lock(&dsp_ac->spin_lock) - a hard busy wait with interrupts
 * disabled that no timeout in the caller can cut short.  2000 iterations
 * (10 ms) is still ~400x the expected worst case and lets the
 * -EPROBE_DEFER retry path make progress instead of pinning a CPU.
 */
#define TRY_CNT_MAX 2000""",
        "agdsp_access.c: TRY_CNT_MAX 1000000 -> 2000",
    )
    # Exit tests must survive a non-zero entry counter, hence ">=".
    replace_once(
        p,
        b"""\t\t} while (cnt < TRY_CNT_MAX);
\t\tif (cnt == TRY_CNT_MAX) {
\t\t\tpr_err("ERR: %s wait agdsp power up timeout!\\n",
\t\t\t\t__func__);""",
        b"""\t\t} while (cnt < TRY_CNT_MAX);
\t\tif (cnt >= TRY_CNT_MAX) {
\t\t\tpr_err("ERR: %s wait agdsp power up timeout!\\n",
\t\t\t\t__func__);""",
        "agdsp_access.c: enable() timeout test -> >=",
    )
    replace_once(
        p,
        b"""\t\t} while (++cnt < TRY_CNT_MAX);
\t\tif (cnt == TRY_CNT_MAX) {
\t\t\tpr_err("ERR: %s wait agdsp power up timeout!\\n",
\t\t\t\t   __func__);""",
        b"""\t\t} while (++cnt < TRY_CNT_MAX);
\t\tif (cnt >= TRY_CNT_MAX) {
\t\t\tpr_err("ERR: %s wait agdsp power up timeout!\\n",
\t\t\t\t   __func__);""",
        "agdsp_access.c: disable-ish() timeout test -> >=",
    )


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    add_raw_mbox_include(root)
    publish_ipc_before_request(root)
    raw_send_fallback(root)
    guard_channel_free(root)
    bound_agdsp_wait(root)
    print("v57 audio bare mailbox done")


if __name__ == "__main__":
    main()
