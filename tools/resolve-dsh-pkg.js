'use strict';
// 用 running Electron 的 ASAR-aware require 解析 DSH 包目录（普通 node 读不了 app.asar）
// 用法（PowerShell）：
//   $env:ELECTRON_RUN_AS_NODE=1; & $env:DSH_NODE_EXECUTABLE tools/resolve-dsh-pkg.js @deepseek-ai/dsh-llm
const path = require('node:path');
const names = process.argv.slice(2);
const anchor = process.env.DSH_INSTALL_DIR;
console.log('anchor:', anchor);
if (!names.length) names.push('@deepseek-ai/dsh-llm');
for (const name of names) {
  try {
    const pkg = require.resolve(name + '/package.json', { paths: [anchor] });
    console.log(name, '=>', path.dirname(pkg));
  } catch (e) {
    console.log(name, '=> ERR', e.message);
  }
}
