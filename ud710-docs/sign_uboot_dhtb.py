#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sign_uboot_dhtb.py -- apply the bootdelay 0->5 patch to a UMS9620 uboot.img and
re-sign it so it is a *valid* Unisoc pre-AVB DHTB + SIMGHDR image.

    python sign_uboot_dhtb.py <stock_uboot.img> <out.img>

Background: the pre-AVB (SPL -> uboot) chain is NOT AVB.  SPL loads the uboot
payload, RSA-PSS-verifies the SIMGHDR block and compares SHA-256 of the payload
against the hash carried in that block.  Editing a single payload byte therefore
invalidates the image; both the hash and the signature must be regenerated.

===============================================================================
EXACT ON-DISK LAYOUT  (verified byte-for-byte against a known-good OEM image,
work/UnisocBypass/examples/uboot_stock.img, and against the stock UMS9620 dump)
===============================================================================

DHTB header -- 512 bytes at file offset 0
  off    len  field / meaning
  0x000   4   magic        "DHTB"
  0x004   4   version      u32 LE, 1
  0x008  32   data_hash    SHA-256 over file bytes [0x200, 0x200+data_size)
  0x028   4   marker1      OEM images (T618): 0xcccccccc / 0xaaaaaaaa;
                           the UMS9620 stock dump has 0x00000000 in both and the
                           parser ignores them, so they are preserved as found
  0x030   8   data_size    u64 LE: payload length, excludes header and SIMGHDR
  0x038  24   field_38/40/48  unused here, preserved
  0x050 432   padding      zeros
  0x200   N   payload      uboot binary, N = data_size

SIMGHDR footer -- starts exactly at 0x200 + data_size
  0x000   8   magic        "SIMGHDR\\0"   (8th byte is NUL)
  0x008   8   version      all zero in OEM images
  0x010   8   data_size    u64 LE, == DHTB data_size
  0x018   8   header_size  u64 LE, == 0x200 (size of the DHTB header)
  0x020   8   sig_struct_size  u64 LE, == 0x254 (size of the sig struct below)
  0x028   8   total_offset u64 LE, == SIMGHDR offset + 0x60 (start of sig block)
  0x030  48   reserved     zeros
  0x060   4   u32 LE 1     (sig struct version)
  0x064   4   u32 LE 2048  (key bits)
  0x068   4   u32 BE 0x10001  (RSA public exponent, big-endian!)
  0x06C 256   modulus N    RSA-2048 public modulus, big-endian
  0x16C  32   hash1        SHA-256 of the payload == DHTB data_hash
  0x18C  32   hash2        constant tied to the signing cert (not recomputed)
  0x1AC   8   end_flags    OEM: 01 00 00 00 00 00 00 00
  0x1B4 256   signature    RSA signature, big-endian, 2048 bits
  (0x2B4 .. 0x494 = 480 bytes of zero padding to the nominal 1172-byte block)

WHAT EXACTLY IS SIGNED
  mHash = SHA-256( bytes[0x16C .. 0x1B4) )      # 72 bytes: hash1||hash2||flags
  signature = RSASSA-PSS, MGF1-SHA256, salt = 32 bytes, emBits = 2047
  i.e. EM = maskedDB || H || 0xBC, s = EM^d mod N.
  (PKCS#1 v1.5 is NOT used -- the decrypted block carries the 0xBC PSS trailer.)

VERIFICATION (what the device's SPL does, reproduced in verify_signed_image())
  1. magic == "SIMGHDR\\0" at 0x200+data_size
  2. SHA-256(payload) == hash1 == DHTB data_hash
  3. PSS-verify signature over SHA-256(hash1||hash2||flags) with the embedded N,e

KEY: the modulus embedded in the stock UMS9620 uboot equals rsa2048_1.pem
(prefix ad7e67e09f57f0a3 -- the SML/TrustOS/UBoot "key B" group), so the private
key in work/UnisocBypass/keys/rsa2048_1.pem can regenerate a genuine signature.
"""

import argparse
import hashlib
import os
import struct
import sys

KEYS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "UnisocBypass", "keys")
PART_SIZE = 0x100000          # uboot partition is 1 MiB

DHTB_HDR_SIZE = 0x200
SIMGHDR_MAGIC = b"SIMGHDR\x00"

# offset of each SIMGHDR field, relative to the SIMGHDR start
SG_MAGIC = 0x000
SG_VERSION = 0x008
SG_DATA_SIZE = 0x010
SG_HEADER_SIZE = 0x018
SG_SIG_STRUCT_SIZE = 0x020
SG_TOTAL_OFFSET = 0x028
SG_VERSION2 = 0x060
SG_KEY_BITS = 0x064
SG_EXPONENT = 0x068
SG_MODULUS = 0x06C
SG_HASH1 = 0x16C
SG_HASH2 = 0x18C
SG_FLAGS = 0x1AC
SG_SIGNATURE = 0x1B4
SG_SIGNATURE_LEN = 0x100
SIGNED_BLOCK = (SG_HASH1, SG_SIGNATURE)     # 72 bytes: hash1 || hash2 || flags

PSS_SALT_LEN = 32


# --------------------------------------------------------------------------- #
# RSA / PSS primitives (pure Python; no network, no external binaries)
# --------------------------------------------------------------------------- #
def load_privkey(pem_path):
    from cryptography.hazmat.primitives import serialization
    k = serialization.load_pem_private_key(open(pem_path, "rb").read(), password=None)
    n = k.private_numbers()
    return n.public_numbers.n, n.public_numbers.e, n.d


def mgf1(seed, length, hfun=hashlib.sha256):
    out = b""
    counter = 0
    while len(out) < length:
        out += hfun(seed + counter.to_bytes(4, "big")).digest()
        counter += 1
    return out[:length]


def pss_encode(mhash, em_bits=2047, salt=None, hlen=32):
    em_len = (em_bits + 7) // 8
    if salt is None:
        salt = os.urandom(PSS_SALT_LEN)
    assert len(salt) == PSS_SALT_LEN and len(mhash) == hlen
    h = hashlib.sha256(b"\x00" * 8 + mhash + salt).digest()
    ps = b"\x00" * (em_len - len(salt) - hlen - 2)
    db = ps + b"\x01" + salt
    masked = bytes(a ^ b for a, b in zip(db, mgf1(h, len(db))))
    top_bits = 8 * em_len - em_bits
    masked = bytes([masked[0] & (0xFF >> top_bits)]) + masked[1:]
    return masked + h + b"\xBC"


def pss_decode(em, em_bits=2047, hlen=32):
    """Return (salt, H) if EM is a structurally valid PSS block, else None."""
    em_len = (em_bits + 7) // 8
    if len(em) != em_len or em[-1] != 0xBC:
        return None
    top_bits = 8 * em_len - em_bits
    masked_db = em[:em_len - hlen - 1]
    h = em[em_len - hlen - 1:-1]
    if top_bits and (masked_db[0] >> (8 - top_bits)):
        return None
    db = bytes(a ^ b for a, b in zip(masked_db, mgf1(h, len(masked_db))))
    db = bytes([db[0] & (0xFF >> top_bits)]) + db[1:]
    try:
        sep = db.index(0x01)
    except ValueError:
        return None
    if any(db[:sep]):
        return None
    return db[sep + 1:], h


def rsa_pss_sign(mhash, n, d, em_bits=2047, salt=None):
    em = pss_encode(mhash, em_bits, salt)
    s = pow(int.from_bytes(em, "big"), d, n)
    return s.to_bytes((n.bit_length() + 7) // 8, "big")


def rsa_pss_verify(sig, mhash, n, e, em_bits=2047):
    """True iff sig is a valid PSS signature of mhash under (n, e)."""
    k = (n.bit_length() + 7) // 8
    if len(sig) != k:
        return False, "signature length %d != %d" % (len(sig), k)
    s = int.from_bytes(sig, "big")
    if s == 0 or s >= n:
        return False, "signature value out of range (s>=n)"
    em = pow(s, e, n).to_bytes(k, "big")
    dec = pss_decode(em, em_bits)
    if dec is None:
        return False, "EM is not a well-formed PSS block"
    salt, h = dec
    if hashlib.sha256(b"\x00" * 8 + mhash + salt).digest() == h:
        return True, "PSS-SHA256 ok, saltlen=%d" % len(salt)
    return False, "PSS hash mismatch"


# --------------------------------------------------------------------------- #
# image parsing / geometry
# --------------------------------------------------------------------------- #
def locate(data):
    """Return dict with header fields and the SIMGHDR offset."""
    if data[0:4] != b"DHTB":
        raise SystemExit("not a DHTB image (magic %r)" % data[0:4])
    data_size = struct.unpack("<Q", data[0x30:0x38])[0]
    sg = DHTB_HDR_SIZE + data_size
    return {
        "version": struct.unpack("<I", data[4:8])[0],
        "data_hash": data[8:0x28],
        "data_size": data_size,
        "simghdr_off": sg,
    }


def verify_signed_image(path, verbose=True):
    """Full device-equivalent check. Returns dict of findings."""
    data = open(path, "rb").read()
    info = locate(data)
    sg = info["simghdr_off"]
    payload = data[DHTB_HDR_SIZE:DHTB_HDR_SIZE + info["data_size"]]
    res = {"path": path, "size": len(data), "data_size": info["data_size"],
           "simghdr_off": sg, "ok": False, "problems": []}

    if sg + SG_SIGNATURE + SG_SIGNATURE_LEN > len(data):
        res["problems"].append("SIMGHDR out of range")
        return res

    magic = data[sg + SG_MAGIC:sg + SG_MAGIC + 8]
    res["magic"] = magic
    if magic != SIMGHDR_MAGIC:
        res["problems"].append("SIMGHDR magic is %r (expected %r)" % (magic, SIMGHDR_MAGIC))

    h1 = data[sg + SG_HASH1:sg + SG_HASH1 + 32]
    h2 = data[sg + SG_HASH2:sg + SG_HASH2 + 32]
    flags = data[sg + SG_FLAGS:sg + SG_SIGNATURE]
    digest = hashlib.sha256(payload).digest()
    res["hash1"] = h1
    res["dhtb_data_hash"] = info["data_hash"]
    res["sha256_payload"] = digest

    if info["data_hash"] != digest:
        res["problems"].append("DHTB data_hash != SHA-256(payload)")
    if h1 != digest:
        res["problems"].append("SIMGHDR hash1 != SHA-256(payload)")

    n = int.from_bytes(data[sg + SG_MODULUS:sg + SG_MODULUS + 256], "big")
    e = int.from_bytes(data[sg + SG_EXPONENT:sg + SG_EXPONENT + 4], "big")
    sig = data[sg + SG_SIGNATURE:sg + SG_SIGNATURE + SG_SIGNATURE_LEN]
    res["modulus_prefix"] = data[sg + SG_MODULUS:sg + SG_MODULUS + 8].hex()
    res["exponent"] = e
    res["sig_present"] = any(sig)

    if not any(sig):
        res["problems"].append("signature is all zero")
        return res

    mhash = hashlib.sha256(h1 + h2 + flags).digest()
    valid, why = rsa_pss_verify(sig, mhash, n, e, n.bit_length() - 1)
    res["pss_valid"] = valid
    res["pss_detail"] = why
    if not valid:
        res["problems"].append("RSA-PSS signature invalid: " + why)

    res["ok"] = not res["problems"]
    return res


def format_report(res):
    lines = []
    lines.append("image            : %s" % res["path"])
    lines.append("file size        : %d bytes (0x%x)" % (res["size"], res["size"]))
    lines.append("DHTB data_size   : 0x%x" % res["data_size"])
    lines.append("SIMGHDR offset   : 0x%x" % res["simghdr_off"])
    lines.append("SIMGHDR magic    : %r" % res.get("magic"))
    lines.append("sha256(payload)  : %s" % res["sha256_payload"].hex())
    lines.append("DHTB data_hash   : %s  [%s]" % (
        res["dhtb_data_hash"].hex(),
        "OK" if res["dhtb_data_hash"] == res["sha256_payload"] else "MISMATCH"))
    lines.append("SIMGHDR hash1    : %s  [%s]" % (
        res["hash1"].hex(),
        "OK" if res["hash1"] == res["sha256_payload"] else "MISMATCH"))
    lines.append("RSA modulus      : %s... (%d bits, e=%#x)" % (
        res["modulus_prefix"], 2048, res.get("exponent", 0)))
    if "pss_valid" in res:
        lines.append("RSA-PSS verify   : %s (%s)" % (
            "VALID" if res["pss_valid"] else "INVALID", res["pss_detail"]))
    lines.append("OVERALL          : %s" % ("VALID / signed" if res["ok"] else "INVALID"))
    for p in res["problems"]:
        lines.append("  ! " + p)
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description="Patch bootdelay and re-sign a Unisoc DHTB+SIMGHDR uboot image")
    ap.add_argument("src", help="stock uboot.img (never modified)")
    ap.add_argument("dst", help="output image path")
    ap.add_argument("--bootdelay", type=int, default=5)
    ap.add_argument("--keys-dir", default=KEYS_DIR)
    args = ap.parse_args()

    src = os.path.abspath(args.src)
    if not 0 <= args.bootdelay <= 9:
        raise SystemExit("bootdelay must be a single digit 0..9")
    if src.lower() == os.path.abspath(args.dst).lower():
        raise SystemExit("refusing to overwrite the source image")

    data = bytearray(open(src, "rb").read())
    info = locate(data)
    sg = info["simghdr_off"]
    print("[*] source      : %s (%d bytes)" % (src, len(data)))
    print("[*] data_size   : 0x%x, SIMGHDR at 0x%x" % (info["data_size"], sg))

    # ---- 1. the one payload edit: bootdelay=0 -> bootdelay=5 -----------------
    needle_old = b"bootdelay=0\x00"
    hits = [i for i in range(len(data)) if data.startswith(b"bootdelay=", i)]
    print("[*] 'bootdelay=' occurrences: %d at %s" % (len(hits), [hex(h) for h in hits]))
    if len(hits) != 1:
        raise SystemExit("expected exactly one bootdelay= occurrence, found %d" % len(hits))
    off = hits[0]
    old_val = data[off + len(b"bootdelay=")]
    if old_val != ord("0"):
        raise SystemExit("bootdelay is %r, not '0' -- nothing to do / wrong image" % chr(old_val))
    new_val = ord(str(args.bootdelay))
    data[off + len(b"bootdelay=")] = new_val
    print("[*] patched     : file 0x%x 'bootdelay=0' -> 'bootdelay=%d'" % (off, args.bootdelay))
    print("[*] verify edit : %r" % bytes(data[off:off + len(needle_old)]))

    # ---- 2. recompute the payload hash --------------------------------------
    payload = bytes(data[DHTB_HDR_SIZE:DHTB_HDR_SIZE + info["data_size"]])
    digest = hashlib.sha256(payload).digest()
    data[0x08:0x28] = digest                      # DHTB data_hash
    data[sg + SG_HASH1:sg + SG_HASH1 + 32] = digest   # SIMGHDR hash1
    # hash2 and end_flags are cert-bound constants -> left exactly as found.
    h2 = bytes(data[sg + SG_HASH2:sg + SG_HASH2 + 32])
    flags = bytes(data[sg + SG_FLAGS:sg + SG_SIGNATURE])

    # ---- 3. restore the SIMGHDR magic --------------------------------------
    had_magic = bytes(data[sg + SG_MAGIC:sg + SG_MAGIC + 8]) == SIMGHDR_MAGIC
    data[sg + SG_MAGIC:sg + SG_MAGIC + 8] = SIMGHDR_MAGIC
    print("[*] SIMGHDR magic: %s" % ("already present" if had_magic else "was zeroed in stock -> restored"))

    # ---- 4. re-sign: mHash = SHA256(hash1 || hash2 || flags) ----------------
    mhash = hashlib.sha256(digest + h2 + flags).digest()
    n, e, d = load_privkey(os.path.join(args.keys_dir, "rsa2048_1.pem"))
    n_img = int.from_bytes(data[sg + SG_MODULUS:sg + SG_MODULUS + 256], "big")
    if n != n_img:
        raise SystemExit("image modulus does not match rsa2048_1.pem -- wrong key, refusing")
    print("[*] key         : rsa2048_1.pem (modulus matches image: %s...)" %
          n.to_bytes(256, "big")[:8].hex())

    salt = hashlib.sha256(b"uboot-bootdelay5-salt").digest()[:PSS_SALT_LEN]
    sig = rsa_pss_sign(mhash, n, d, em_bits=n.bit_length() - 1, salt=salt)
    data[sg + SG_SIGNATURE:sg + SG_SIGNATURE + SG_SIGNATURE_LEN] = sig

    # ---- 5. size must stay exactly 1 MiB -----------------------------------
    if len(data) != PART_SIZE:
        raise SystemExit("refusing: output would be %d bytes, expected %d" % (len(data), PART_SIZE))

    os.makedirs(os.path.dirname(os.path.abspath(args.dst)) or ".", exist_ok=True)
    with open(args.dst, "wb") as f:
        f.write(data)
    print("[*] written     : %s (%d bytes)" % (args.dst, len(data)))

    # ---- 6. self-verify ----------------------------------------------------
    res = verify_signed_image(args.dst)
    print("\n" + format_report(res))
    if not res["ok"]:
        raise SystemExit(1)
    print("\n[+] output is a VALID DHTB+SIMGHDR signed image")
    return 0


if __name__ == "__main__":
    sys.exit(main())
