# ADOFAI Studio | Copyright (c) 2026 iDQhonefully | Apache-2.0 | github.com/iDQhonefully/adofai-studio
import zipfile, struct, sys
ckpt = r"<DATA>\model.ckpt"
print("file size:", __import__('os').path.getsize(ckpt), flush=True)
try:
    z = zipfile.ZipFile(ckpt, 'r')
except Exception as e:
    print("ZIP_OPEN_ERROR:", repr(e), flush=True); sys.exit(0)
infos = z.infolist()
print("num entries:", len(infos), flush=True)
bad=0
for i in infos:
    try:
        # verify CRC without extracting fully? use testzip
        pass
    except: bad+=1
# testzip checks CRCs
badname = z.testzip()
print("first bad CRC member (testzip):", badname, flush=True)
# list data/* members sizes
data_members = [i for i in infos if i.filename.startswith('archive/data/')]
print("num data members:", len(data_members), flush=True)
for i in sorted(data_members, key=lambda x:x.filename)[:8]:
    print("  ", i.filename, "csize", i.compress_size, "size", i.file_size, "crc", hex(i.CRC), flush=True)
# inspect data/24 specifically
t = [i for i in infos if i.filename=='archive/data/24']
if t:
    i=t[0]
    print("data/24:", "csize", i.compress_size, "size", i.file_size, "crc", hex(i.CRC), "method", i.compress_type, flush=True)
    try:
        b = z.read(i)
        print("  read OK bytes:", len(b), flush=True)
    except Exception as e:
        print("  READ_ERROR:", repr(e), flush=True)
# read data.pkl header
pk = [i for i in infos if i.filename=='archive/data.pkl']
if pk:
    try:
        b = z.read(pk[0])
        print("data.pkl size:", len(b), flush=True)
    except Exception as e:
        print("data.pkl READ_ERROR:", repr(e), flush=True)
