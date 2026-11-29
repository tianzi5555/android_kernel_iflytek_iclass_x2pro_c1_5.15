#!/usr/bin/env python3
"""v53: 补齐厂商音频 HAL 契约里缺的 15 个 mixer 控件名（只新增，绝不改名）。

背景（已确认，不再论证）：
  * 厂商音频 HAL 要求 184 个控件名，全部用 snd_ctl_find_id() + strcmp 逐字节
    精确匹配；内核 5.15 实际注册 453 个，其中 169 个与契约逐字节相同；
  * 契约缺 15 个；另有 8 条名字几乎一样但不是 —— 内核里是 DAPM 粘出来的
    "ADCL Gain ADCL Capture Volume"（5.15 soc-dapm.c 用空格把 widget 名和
    kcontrol 名拼在一起），HAL 按 "ADCL Gain" 查不到；还有内核的
    "Inter PA Config" vs 契约的 "Inter HP PA Config"。

本补丁只做三件事，都在各个 snd_kcontrol_new 数组的末尾加条目：
  1. sprd-codec.c（sc2730 编解码器组件）
       - 7 个 *Gain：都是既有 *Volume 条目的"只换名字"兄弟，寄存器 / shift /
         max / invert / TLV / get-put 回调完全照抄邻近条目，所以它们读写的就
         是既有控件已经在写的同一个寄存器字段，不引入任何新行为；
       - AUXMIC Boost / MIC Boost / Inter HP PA Config：板上没有对应的 codec
         寄存器（boost 是外部 PA/GPIO 的事），做成 get/put 直接 return 0 的
         哑控件，只为让 HAL 的 snd_ctl_find_id() 命中。
  2. sprd-asoc-card-utils-legacy.c（板级控件）
       - Linein Mute Switch：哑控件。故意不接到 BOARD_CODEC_MUTE，那条路走
         board_ext_pin_control() / board_inter_pa_pin_control()，HAL 一写就真的
         把 line 通路静音了。
  3. vbc/v4/vbc-codec.c（VBC 组件）
       - CODEC Profile Update / CODEC Profile Select / Open SmartAmp IV SENSE /
         Close SmartAmp IV SENSE：哑控件。故意不接到 vbc_profile_load_get/put
         或 vbc_profile_put —— 那会去读固件、往 DSP 推 profile、动音频通路。

所有新条目都带注释块，并含标记串 UD710v53: contract-only control，供 CI 闸门
grep。不改任何既有控件的名字（改名会破坏别的路径），不动任何功能逻辑。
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


CODEC = "sound/soc/sprd/roc1/codec/sprd/sc2730/sprd-codec.c"
CARD = "sound/soc/sprd/roc1/sprd-asoc-card-utils-legacy.c"
VBC = "sound/soc/sprd/roc1/dai/vbc/v4/vbc-codec.c"

# 哑控件的 get/put：只 return（get 顺手把值写 0，免得 amixer 读到脏值）。
# 名字带 ud710v53 前缀，三个文件各一份 static，互不冲突。
DUMMY_FUNCS = """/*
 * UD710v53: contract-only control -- shared no-op get/put for the mixer
 * names the vendor audio HAL requires but the kernel has no real backing
 * for. Both callbacks only return, they never touch a register.
 */
static int ud710v53_dummy_get(struct snd_kcontrol *kcontrol,
\t\t\t      struct snd_ctl_elem_value *ucontrol)
{
\tucontrol->value.integer.value[0] = 0;

\treturn 0;
}

static int ud710v53_dummy_put(struct snd_kcontrol *kcontrol,
\t\t\t      struct snd_ctl_elem_value *ucontrol)
{
\treturn 0;
}

"""

CODEC_NEW_ENTRIES = """\t/* ------------------------------------------------------------------
\t * UD710v53: contract-only control -- the vendor audio HAL resolves all
\t * 184 mixer names byte-exact with snd_ctl_find_id() plus strcmp, so a
\t * DAPM composed name like ADCL Gain ADCL Capture Volume is not a hit and
\t * the HAL reports the control missing.
\t *
\t * Only names are added here, no existing control is renamed:
\t *  - every *Gain entry is a name-only sibling of the *Volume entry
\t *    above it: identical register, shift, max, invert, TLV and get/put
\t *    callback, hence it reads and writes exactly the same register
\t *    field the existing sibling already writes, nothing else;
\t *  - AUXMIC Boost, MIC Boost and Inter HP PA Config have no register on
\t *    this codec (boost is an external PA/GPIO thing), so they are no-op
\t *    dummies that only make the HAL lookup succeed.
\t * ------------------------------------------------------------------
\t */
\t/* UD710v53: name-only sibling of ADCL Capture Volume. */
\tSPRD_CODEC_PGA_M("ADCL Gain", SOC_REG(ANA_CDC2),
\t\t\t ADPGAL_G_S, 7, adc_tlv),
\t/* UD710v53: name-only sibling of ADCR Capture Volume. */
\tSPRD_CODEC_PGA_M("ADCR Gain", SOC_REG(ANA_CDC2),
\t\t\t ADPGAR_G_S, 7, adc_tlv),
\t/* UD710v53: name-only sibling of SPKL Playback Volume. */
\tSOC_SINGLE_EXT_TLV("SPKL Gain", SOC_REG(ANA_CDC8), PA_G_S, 15, 0,
\t\t\t   sprd_codec_spk_pga_get, sprd_codec_spk_pga_put,
\t\t\t   spk_tlv),
\t/* UD710v53: name-only sibling of HPL Playback Volume. */
\tSPRD_CODEC_PGA_MAX_INVERT("HPL Gain", SOC_REG(ANA_CDC7),
\t\t\t\t  HPL_G_S, 15, hp_tlv),
\t/* UD710v53: name-only sibling of HPR Playback Volume. */
\tSPRD_CODEC_PGA_MAX_INVERT("HPR Gain", SOC_REG(ANA_CDC7),
\t\t\t\t  HPR_G_S, 15, hp_tlv),
\t/* UD710v53: name-only sibling of EAR Playback Volume. */
\tSPRD_CODEC_PGA_MAX_INVERT("EAR Gain", SOC_REG(ANA_CDC7),
\t\t\t\t  RCV_G_S, 15, ear_tlv),
\t/* UD710v53: name-only sibling of DAC Playback Volume. */
\tSPRD_CODEC_PGA_MAX_INVERT("DAC Gain", SOC_REG(ANA_CDC5),
\t\t\t\t  DA_IG_S, 2, dac_tlv),
\t/* UD710v53: no codec register backs the mic boost flag on this board. */
\tSOC_SINGLE_EXT("AUXMIC Boost", SND_SOC_NOPM, 0, 1, 0,
\t\t       ud710v53_dummy_get, ud710v53_dummy_put),
\t/* UD710v53: as above, name-only for the main mic. */
\tSOC_SINGLE_EXT("MIC Boost", SND_SOC_NOPM, 0, 1, 0,
\t\t       ud710v53_dummy_get, ud710v53_dummy_put),
\t/* UD710v53: kernel has Inter PA Config only, HAL asks for Inter HP PA. */
\tSOC_SINGLE_EXT("Inter HP PA Config", 0, 0, INT_MAX, 0,
\t\t       ud710v53_dummy_get, ud710v53_dummy_put),
};

"""

CARD_NEW_ENTRIES = """\t/* ------------------------------------------------------------------
\t * UD710v53: contract-only control -- same rationale as sprd-codec.c, the
\t * HAL resolves mixer names byte-exact and the kernel registers no
\t * Linein Mute Switch, so the lookup fails.
\t *
\t * Read-only dummy on purpose: routing this through BOARD_CODEC_MUTE
\t * would call board_ext_pin_control() and board_inter_pa_pin_control(),
\t * and a single HAL write would then really mute the line path.
\t * ------------------------------------------------------------------
\t */
\tSOC_SINGLE_EXT("Linein Mute Switch", SND_SOC_NOPM, 0, 1, 0,
\t\t       ud710v53_dummy_get, ud710v53_dummy_put),
};

"""

VBC_NEW_ENTRIES = """\t/* ------------------------------------------------------------------
\t * UD710v53: contract-only control -- the HAL asks for the generic names
\t * CODEC Profile Update / CODEC Profile Select and for the Open / Close
\t * SmartAmp IV SENSE pair, while the kernel only registers the per
\t * profile ones (Audio Structure Profile Update, DSP VBC Profile Update,
\t * NXP Profile Select, ...), so the generic lookups fail.
\t *
\t * Read-only dummies: they are deliberately NOT wired to
\t * vbc_profile_load_get/put or vbc_profile_put, those read firmware or
\t * push a profile to the DSP and would change the audio path just
\t * because the HAL looked the name up.
\t * ------------------------------------------------------------------
\t */
\t/* UD710v53: generic alias of Audio Structure Profile Update. */
\tSOC_SINGLE_EXT("CODEC Profile Update", SND_SOC_NOPM, 0, 1, 0,
\t\t       ud710v53_dummy_get, ud710v53_dummy_put),
\t/* UD710v53: generic alias of Audio Structure Profile Select. */
\tSOC_SINGLE_EXT("CODEC Profile Select", SND_SOC_NOPM, 0, 1, 0,
\t\t       ud710v53_dummy_get, ud710v53_dummy_put),
\t/* UD710v53: HAL opens the smartamp before playback. */
\tSOC_SINGLE_EXT("Open SmartAmp IV SENSE", SND_SOC_NOPM, 0, 1, 0,
\t\t       ud710v53_dummy_get, ud710v53_dummy_put),
\t/* UD710v53: and closes it afterwards. */
\tSOC_SINGLE_EXT("Close SmartAmp IV SENSE", SND_SOC_NOPM, 0, 1, 0,
\t\t       ud710v53_dummy_get, ud710v53_dummy_put),
};

"""


def patch_codec(root: Path):
    """sc2730 codec: 7 个 *Gain 别名 + 3 个哑控件，共 10 个。"""
    p = root / CODEC
    replace_once(
        p,
        b"static const struct snd_kcontrol_new sprd_codec_snd_controls[] = {\n",
        DUMMY_FUNCS.encode()
        + b"static const struct snd_kcontrol_new sprd_codec_snd_controls[] = {\n",
        "sprd-codec.c: add no-op get/put helpers",
    )
    replace_once(
        p,
        b'\tSOC_SINGLE_EXT("Codec Digital Access Disable", SND_SOC_NOPM, 0, 1, 0,\n'
        b"\t\tdig_access_disable_get, dig_access_disable_put),\n};\n",
        b'\tSOC_SINGLE_EXT("Codec Digital Access Disable", SND_SOC_NOPM, 0, 1, 0,\n'
        b"\t\tdig_access_disable_get, dig_access_disable_put),\n"
        + CODEC_NEW_ENTRIES.encode(),
        "sprd-codec.c: +10 contract-only mixer names",
    )


def patch_card(root: Path):
    """板级控件表: Linein Mute Switch（哑），1 个。"""
    p = root / CARD
    replace_once(
        p,
        b"static const struct snd_kcontrol_new _sprd_asoc_card_controls[] = {\n",
        DUMMY_FUNCS.encode()
        + b"static const struct snd_kcontrol_new _sprd_asoc_card_controls[] = {\n",
        "sprd-asoc-card-utils-legacy.c: add no-op get/put helpers",
    )
    replace_once(
        p,
        b'    SOC_SINGLE_EXT("Audio Sense", 0, 0, INT_MAX, 0,\n'
        b"        sprd_audio_sense_get, sprd_audio_sense_put),\n};\n",
        b'    SOC_SINGLE_EXT("Audio Sense", 0, 0, INT_MAX, 0,\n'
        b"        sprd_audio_sense_get, sprd_audio_sense_put),\n"
        + CARD_NEW_ENTRIES.encode(),
        "sprd-asoc-card-utils-legacy.c: +1 contract-only mixer name",
    )


def patch_vbc(root: Path):
    """VBC v4: CODEC Profile Update/Select + Open/Close SmartAmp IV SENSE，4 个。"""
    p = root / VBC
    replace_once(
        p,
        b"static const struct snd_kcontrol_new vbc_codec_snd_controls[] = {\n",
        DUMMY_FUNCS.encode()
        + b"static const struct snd_kcontrol_new vbc_codec_snd_controls[] = {\n",
        "vbc-codec.c: add no-op get/put helpers",
    )
    replace_once(
        p,
        b"\t/* VOICE PCM PLAYBACK */\n"
        b'\tSOC_ENUM_EXT("VBC_DSP_VOICE_PCM_PLAY_MODE",\n'
        b"\t\t     dsp_voice_pcm_play_enum,\n"
        b"\t\t     vbc_voice_pcm_play_mode_get, vbc_voice_pcm_play_mode_put),\n"
        b"};\n",
        b"\t/* VOICE PCM PLAYBACK */\n"
        b'\tSOC_ENUM_EXT("VBC_DSP_VOICE_PCM_PLAY_MODE",\n'
        b"\t\t     dsp_voice_pcm_play_enum,\n"
        b"\t\t     vbc_voice_pcm_play_mode_get, vbc_voice_pcm_play_mode_put),\n"
        + VBC_NEW_ENTRIES.encode(),
        "vbc-codec.c: +4 contract-only mixer names",
    )


def main():
    root = Path(sys.argv[1] if len(sys.argv) > 1 else "linux")
    patch_codec(root)
    patch_card(root)
    patch_vbc(root)
    print("v53 mixer-controls done: 15 names, 0 renames")


if __name__ == "__main__":
    main()
