#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把贡献者头像做成"真·圆形"PNG，供「关于」页的贡献者卡片使用。

为什么非得预处理，而不是只靠 CSS：
  index.html 里已经写了 `border-radius:50%`，但那只在**这个页面**管用。
  把图本身裁成带 alpha 的圆，才是"这张图就是圆的"——换任何地方用都不会露方角。

为什么不用 Pillow：本机唯一的解释器里没有 PIL / imageio / cv2。
链路：内置 ffmpeg 解码 JPEG → 中心正方形裁剪 → 缩放到统一 SIZE
      → numpy 算 1px 抗锯齿的圆形 alpha → 手写 PNG(RGBA)

输出**同时写两棵树**（dev 树 + 便携包树），因为跑着的程序是从包里 serve 的。

用法：
  <REPO>/audio-sep/runtime/python.exe gui/tools/mk_avatar.py
  # 换头像：把新图放进 SRC_DIR（同名即可），重跑本脚本，重启程序。
"""
import os
import struct
import subprocess
import sys
import zlib

import numpy as np

FF = r"<REPO>\audio-sep\ffmpeg\ffmpeg.exe"
SRC_DIR = r"<DESKTOP>\pict"

SIZE = 64          # 2 倍于 GitHub 的 32px 显示尺寸 —— 高分屏下不糊

# 源图 -> 输出文件名（两棵树同名）
JOBS = [
    ("LINIX099.jpg",     "avatar-linix.png"),
    ("iDQhonefully.jpg", "avatar-idq.png"),
]

# 两棵树的 gui/ 目录：改完两边一起落，缺一不可（用环境变量指定自己的目录）
OUT_DIRS = [
    os.path.join(os.environ.get("ADOFAI_STUDIO_ROOT", r"<REPO>"), "gui"),
    os.path.join(os.environ.get("ADOFAI_PKG_ROOT", r"<PKG>"), "gui"),
]


def load_rgb(path, size):
    """ffmpeg：取中心正方形 → 缩放到 size×size → rgb24 原始像素走 stdout。"""
    vf = "crop='min(iw,ih)':'min(iw,ih)',scale=%d:%d:flags=lanczos" % (size, size)
    p = subprocess.run(
        [FF, "-v", "error", "-i", path, "-vf", vf,
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        capture_output=True)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg 失败: " + p.stderr.decode("utf-8", "replace"))
    buf = np.frombuffer(p.stdout, dtype=np.uint8)
    want = size * size * 3
    if buf.size != want:
        raise RuntimeError("像素数不对: got %d want %d" % (buf.size, want))
    return buf.reshape(size, size, 3)


def circle_alpha(size):
    """1px 抗锯齿的圆形遮罩：a = clamp(r - d + 0.5, 0, 1)。

    那个 +0.5（像素中心偏移）是命门：不加就是硬锯齿边。
    """
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float64)
    c = size / 2.0
    d = np.hypot(xx + 0.5 - c, yy + 0.5 - c)
    return np.round(np.clip(c - d + 0.5, 0.0, 1.0) * 255.0).astype(np.uint8)


def write_png_rgba(path, rgb, alpha):
    """零依赖写 8bit RGBA PNG（colortype 6）。"""
    h, w = alpha.shape
    raw = np.empty((h, w * 4), dtype=np.uint8)
    raw[:, 0::4] = rgb[:, :, 0]
    raw[:, 1::4] = rgb[:, :, 1]
    raw[:, 2::4] = rgb[:, :, 2]
    raw[:, 3::4] = alpha
    body = b"".join(b"\x00" + raw[y].tobytes() for y in range(h))   # 每行 filter=0

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    blob = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(body, 9)) + chunk(b"IEND", b""))
    with open(path, "wb") as f:
        f.write(blob)
    return len(blob)


def read_png_rgba(path):
    """把刚写出来的 PNG 解回来 —— 证明文件本身合法（不是"写了就算"）。"""
    b = open(path, "rb").read()
    if b[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError("PNG 签名不对")
    i, idat, w, h, ct = 8, b"", 0, 0, 0
    while i < len(b):
        ln = struct.unpack(">I", b[i:i + 4])[0]
        tag, data = b[i + 4:i + 8], b[i + 8:i + 8 + ln]
        crc = struct.unpack(">I", b[i + 8 + ln:i + 12 + ln])[0]
        if crc != (zlib.crc32(tag + data) & 0xFFFFFFFF):
            raise RuntimeError("chunk %s CRC 校验失败" % tag)
        if tag == b"IHDR":
            w, h, _bd, ct = struct.unpack(">IIBB", data[:10])
        elif tag == b"IDAT":
            idat += data
        i += 12 + ln
    if ct != 6:
        raise RuntimeError("colortype 应为 6(RGBA)，实际 %d" % ct)
    body = zlib.decompress(idat)
    stride = w * 4
    out = np.empty((h, w, 4), dtype=np.uint8)
    for y in range(h):
        off = y * (stride + 1)
        if body[off] != 0:
            raise RuntimeError("第 %d 行 filter byte 非 0" % y)
        out[y] = np.frombuffer(body[off + 1:off + 1 + stride],
                               dtype=np.uint8).reshape(w, 4)
    return out


def main():
    if not os.path.exists(FF):
        sys.exit("找不到 ffmpeg: " + FF)
    alpha = circle_alpha(SIZE)

    # ---- 先生成到内存，自检通过再落盘：免得写出一张坏图把界面搞花 ----
    made = []
    for src_name, out_name in JOBS:
        src = os.path.join(SRC_DIR, src_name)
        if not os.path.exists(src):
            sys.exit("找不到头像源文件: " + src)
        rgb = load_rgb(src, SIZE)
        made.append((src_name, out_name, rgb))
        print("%-20s -> %-20s %dx%d" % (src_name, out_name, SIZE, SIZE))

    # ---- 自检 1：alpha 的形状必须是个圆 ----
    print("\n--- alpha 自检 (%dx%d) ---" % (SIZE, SIZE))
    c = SIZE // 2
    print("圆心 (32,32)   a=%d      应 255" % alpha[c, c])
    print("四角           a=%d,%d,%d,%d  应 0"
          % (alpha[0, 0], alpha[0, -1], alpha[-1, 0], alpha[-1, -1]))
    # 半径 32、像素中心偏移 0.5 ⇒ 四边中点距圆心 31.5，落在圆**内**（不是 0！）
    print("四边中点       a=%d,%d,%d,%d  应 255（距圆心 31.5 < 32）"
          % (alpha[0, c], alpha[-1, c], alpha[c, 0], alpha[c, -1]))
    ring = alpha[(alpha > 0) & (alpha < 255)]
    print("抗锯齿过渡带   %d 个像素  应 >0" % ring.size)
    frac = (alpha == 255).sum() / float(SIZE * SIZE)
    ok_frac = 0.74 < frac < 0.80
    print("不透明占比     %.4f  理想 pi/4=%.4f  %s"
          % (frac, 3.141592653589793 / 4, "OK" if ok_frac else "!! 偏离"))
    assert alpha[c, c] == 255 and alpha[0, 0] == 0 and ring.size > 0 and ok_frac

    # ---- 落盘：每张图写进所有输出树 ----
    print("\n--- 写入 ---")
    for src_name, out_name, rgb in made:
        for out_dir in OUT_DIRS:
            if not os.path.isdir(out_dir):
                print("  ⚠ 跳过不存在的目录: " + out_dir)
                continue
            dst = os.path.join(out_dir, out_name)
            n = write_png_rgba(dst, rgb, alpha)

            # ---- 自检 2：PNG 能解回来、alpha 一致、内容不是一片空白 ----
            img = read_png_rgba(dst)
            assert img.shape == (SIZE, SIZE, 4), img.shape
            assert np.array_equal(img[:, :, 3], alpha), "回读 alpha 与预期圆不符"
            assert np.array_equal(img[:, :, :3], rgb), "回读 RGB 与 ffmpeg 解出的不符"
            inside = img[:, :, :3][alpha > 200]
            sd = float(inside.std())
            assert sd > 8.0, "头像内容疑似空白（标准差过小）"
            print("  %-46s %6d bytes  圆内均值 %s 标准差 %.1f"
                  % (dst, n, inside.mean(axis=0).round(1).tolist(), sd))

    print("\nALL PASS")


if __name__ == "__main__":
    main()
