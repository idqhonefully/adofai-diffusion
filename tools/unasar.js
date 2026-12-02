// 零依赖解析 Electron app.asar（避免往 C 盘装 npm 包）
// 用法: node unasar.js <app.asar> <输出目录>
const fs = require("fs");
const path = require("path");

const src = process.argv[2];
const out = process.argv[3];
if (!src || !out) {
  console.error("用法: node unasar.js <app.asar> <outDir>");
  process.exit(2);
}

const buf = fs.readFileSync(src);

// asar header = Pickle( Pickle(String) )
const headerSize = buf.readUInt32LE(4);            // header pickle 总大小
const headerBuf = buf.slice(8, 8 + headerSize);    // header pickle
const hpSize = headerBuf.readUInt32LE(0);          // 其 payload 大小
const payload = headerBuf.slice(4, 4 + hpSize);
const strLen = payload.readUInt32LE(0);
const headerStr = payload.toString("utf8", 4, 4 + strLen);
const header = JSON.parse(headerStr);
const baseOffset = 8 + headerSize;

let nFiles = 0, nDirs = 0;
const unpackedList = [];

function walk(node, rel) {
  for (const name of Object.keys(node.files || {})) {
    const info = node.files[name];
    const p = rel ? rel + "/" + name : name;
    if (info.files) {
      fs.mkdirSync(path.join(out, p), { recursive: true });
      nDirs++;
      walk(info, p);
    } else {
      if (info.unpacked) unpackedList.push(p);
      const off = baseOffset + Number(info.offset);
      const content = buf.slice(off, off + Number(info.size));
      const dst = path.join(out, p);
      fs.mkdirSync(path.dirname(dst), { recursive: true });
      fs.writeFileSync(dst, content);
      nFiles++;
    }
  }
}
walk(header, "");

console.log("OK files=" + nFiles + " dirs=" + nDirs);
if (unpackedList.length) {
  console.log("unpacked(内容在外面, size=0): " + unpackedList.join(", "));
}
console.log("--- 顶层 ---");
Object.keys(header.files || {}).forEach(function (k) {
  const i = header.files[k];
  console.log((i.files ? "DIR   " : "FILE  ") + k + (i.size ? "   " + i.size + "B" : ""));
});
