# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
"""make-icon.py —— 把 gui/icon.ico 那张 256 单尺寸大图重打包成多尺寸 .ico。

为什么要重打包：原图只有一张 256×256（还是 PNG 压的，2.8 MB），Windows 任务栏要的是
16/24/32/48 这些尺寸 —— 拿 256 硬缩会糊，而且 2.8 MB 塞进 exe 纯属浪费。
自己生成一份多尺寸的（16/24/32/48/64/128/256），任务栏、Alt+Tab、资源管理器全都清爽。

为什么不用 Pillow：项目 python313 里没装 PIL，为了个图标去装库不值（而且不许动 C 盘）。
这里只需要「PNG 解码 + 盒式降采样 + PNG 编码」，标准库 struct/zlib 足够。

用法：
  python313/python.exe app-cs/tools/make-icon.py [源.ico] [目标.ico]
  默认 源=<REPO>/gui/icon.ico  目标=<REPO>/app-cs/src/AdofaiStudio.App/app.ico
"""
import os
import struct
import sys
import zlib

SIZES = [16, 24, 32, 48, 64, 128, 256]

SRC = sys.argv[1] if len(sys.argv) > 1 else r"<REPO>/gui/icon.ico"
DST = sys.argv[2] if len(sys.argv) > 2 else r"<REPO>/app-cs/src/AdofaiStudio.App/app.ico"


# --------------------------------------------------------------------- PNG 解码

def _paeth(a, b, c):
    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def png_decode(data):
    """只支持 8 位、非隔行 —— 我们自己的源图就是这个规格。返回 (w, h, ch, bytearray)。"""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是 PNG")
    pos, idat = 8, bytearray()
    w = h = None
    ct = None
    while pos + 8 <= len(data):
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, bd, ct, comp, filt, inter = struct.unpack(">IIBBBBB", body)
            if bd != 8 or inter != 0:
                raise ValueError("只支持 8 位非隔行 PNG（本图 bd=%d inter=%d）" % (bd, inter))
        elif typ == b"IDAT":
            idat += body
        elif typ == b"IEND":
            break
        pos += 12 + ln

    ch = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ct]
    raw = zlib.decompress(bytes(idat))
    stride = w * ch
    out = bytearray(h * stride)
    prev = bytearray(stride)
    p = 0
    for y in range(h):
        f = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if f == 1:
            for i in range(ch, stride):
                line[i] = (line[i] + line[i - ch]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                a = line[i - ch] if i >= ch else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - ch] if i >= ch else 0
                b = prev[i]
                c = prev[i - ch] if i >= ch else 0
                line[i] = (line[i] + _paeth(a, b, c)) & 255
        elif f != 0:
            raise ValueError("未知 PNG 滤波类型 %d" % f)
        out[y * stride:(y + 1) * stride] = line
        prev = line
    return w, h, ch, out


# --------------------------------------------------------------------- PNG 编码

def _chunk(typ, body):
    return struct.pack(">I", len(body)) + typ + body + struct.pack(">I", zlib.crc32(typ + body) & 0xFFFFFFFF)


def png_encode(w, h, ch, pix):
    ct = {1: 0, 3: 2, 4: 6}[ch]
    stride = w * ch
    raw = bytearray()
    for y in range(h):
        raw.append(0)                       # 滤波类型 0（None）—— 换来实现简单，我们图很小
        raw += pix[y * stride:(y + 1) * stride]
    return (b"\x89PNG\r\n\x1a\n"
            + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, ct, 0, 0, 0))
            + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


# --------------------------------------------------------------------- 缩放

def box_down(w, h, ch, pix, size):
    """盒式降采样：每个目标像素取源图对应块的均值。比最近邻干净得多。"""
    if size == w and size == h:
        return pix
    out = bytearray(size * size * ch)
    for y in range(size):
        y0 = y * h // size
        y1 = max(y0 + 1, (y + 1) * h // size)
        for x in range(size):
            x0 = x * w // size
            x1 = max(x0 + 1, (x + 1) * w // size)
            acc = [0] * ch
            n = 0
            for yy in range(y0, y1):
                base = yy * w * ch
                for xx in range(x0, x1):
                    o = base + xx * ch
                    for c in range(ch):
                        acc[c] += pix[o + c]
                    n += 1
            o = (y * size + x) * ch
            for c in range(ch):
                out[o + c] = acc[c] // n
    return out


# --------------------------------------------------------------------- ICO 组装

def read_ico_first_png(path):
    d = open(path, "rb").read()
    _, typ, n = struct.unpack("<HHH", d[:6])
    if typ != 1:
        raise ValueError("不是 ICO")
    for i in range(n):
        off = 6 + i * 16
        _w, _h, _c, _r, _pl, _bc, size, ofs = struct.unpack("<BBBBHHII", d[off:off + 16])
        blob = d[ofs:ofs + size]
        if blob[:8] == b"\x89PNG\r\n\x1a\n":
            return blob
    raise ValueError("这个 ICO 里没有 PNG 形式的数据（老式 BMP 形式本脚本不处理）")


def write_multi_ico(entries, path):
    """entries = [(size, png_bytes)]；256 的宽高字节要写 0（ICO 规范）。"""
    n = len(entries)
    header = struct.pack("<HHH", 0, 1, n)
    offset = 6 + 16 * n
    dirs = bytearray()
    blob = bytearray()
    for size, png in entries:
        b = 0 if size >= 256 else size
        dirs += struct.pack("<BBBBHHII", b, b, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
        blob += png
    open(path, "wb").write(bytes(header) + bytes(dirs) + bytes(blob))


def main():
    print("源:", SRC)
    src_png = read_ico_first_png(SRC)
    w, h, ch, pix = png_decode(src_png)
    print("源图: %dx%d  通道=%d  源 PNG=%d 字节" % (w, h, ch, len(src_png)))

    entries = []
    for size in SIZES:
        if size > max(w, h):
            continue
        small = box_down(w, h, ch, pix, size)
        png = png_encode(size, size, ch, small)
        entries.append((size, png))
        print("  %3d×%-3d → %6d 字节" % (size, size, len(png)))

    os.makedirs(os.path.dirname(DST), exist_ok=True)
    write_multi_ico(entries, DST)
    print("已写出:", DST, os.path.getsize(DST), "字节 /", len(entries), "个尺寸")

    # 自检：读回来核对目录项，别写出个坏 ICO 就去编译
    back = open(DST, "rb").read()
    _, t, cnt = struct.unpack("<HHH", back[:6])
    assert t == 1 and cnt == len(entries), "ICO 目录项数量不对"
    total = 0
    for i in range(cnt):
        off = 6 + i * 16
        bw, bh, _c, _r, _pl, _bc, size, ofs = struct.unpack("<BBBBHHII", back[off:off + 16])
        assert back[ofs:ofs + 8] == b"\x89PNG\r\n\x1a\n", "第 %d 项不是 PNG 载荷" % i
        assert ofs + size <= len(back), "第 %d 项越界" % i
        total += size
        print("  校验 %3d×%-3d 载荷 %6d 字节 @%d" % (bw or 256, bh or 256, size, ofs))
    print("校验通过；总载荷 %d 字节（原图 2843610 字节）" % total)


if __name__ == "__main__":
    main()
