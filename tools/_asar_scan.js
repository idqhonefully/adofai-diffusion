// 一次性工具：从 asar 中提取包含指定关键词的文件（asar 不压缩，直接读）
const fs = require('fs'), path = require('path');
const asarPath = process.argv[2];
const needles = process.argv[3].split('|');
const outDir = process.argv[4];

const buf = fs.readFileSync(asarPath);
const jsonStart = buf.indexOf('{"files":');
if (jsonStart < 0) { console.error('no header'); process.exit(1); }
let lenA = buf.readUInt32LE(jsonStart - 4);
if (lenA <= 0 || lenA > 1e7) lenA = buf.readUInt32LE(jsonStart - 8);
let header = null;
for (let L = lenA; L <= lenA + 8; L++) {
  try { header = JSON.parse(buf.slice(jsonStart, jsonStart + L).toString('utf8').replace(/\u0000+$/, '')); break; } catch (e) { }
}
if (!header) {
  for (let L = 2000; L < 6000; L++) {
    try { header = JSON.parse(buf.slice(jsonStart, jsonStart + L).toString('utf8').replace(/\u0000+$/, '')); break; } catch (e) { }
  }
}
if (!header) { console.error('header parse fail'); process.exit(2); }
const dataOffset = jsonStart + Math.ceil(lenA / 4) * 4;
console.log('jsonStart=' + jsonStart + ' headerLen=' + lenA + ' dataOffset=' + dataOffset);

fs.mkdirSync(outDir, { recursive: true });
let hits = 0, total = 0;
function walk(node, prefix) {
  for (const [name, v] of Object.entries(node.files || {})) {
    const full = prefix ? prefix + '/' + name : name;
    if (v.files) { walk(v, full); continue; }
    total++;
    if (!v.size) continue;
    const content = buf.slice(dataOffset + Number(v.offset), dataOffset + Number(v.offset) + Number(v.size));
    const txt = content.toString('utf8');
    if (needles.some(n => txt.includes(n))) {
      const dst = path.join(outDir, full.replace(/\//g, '__'));
      fs.writeFileSync(dst, content);
      hits++;
      console.log('HIT ' + full + ' (' + v.size + ' B) -> ' + path.basename(dst));
    }
  }
}
walk(header, '');
console.log('files=' + total + ' hits=' + hits);
