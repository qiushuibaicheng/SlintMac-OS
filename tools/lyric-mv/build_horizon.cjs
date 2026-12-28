// Render only the checked-in public vector. Never use a local desktop image.
'use strict'
const fs = require('node:fs')
const path = require('node:path')
const { Resvg } = require('@resvg/resvg-js')

const assets = path.resolve(__dirname, '..', '..', 'ui', 'assets')
const source = path.join(assets, 'horizon.svg')
const target = path.join(assets, 'horizon.png')
const args = process.argv.slice(2)
if (args.length && args.join(' ') !== '--check') throw Error('Usage: node build_horizon.cjs [--check]')
if (!fs.lstatSync(source).isFile()) throw Error('Expected a regular horizon.svg')
const frame = new Resvg(fs.readFileSync(source), {
  fitTo: { mode: 'width', value: 2048 },
  font: { loadSystemFonts: false },
}).render()
if (frame.width !== 2048 || frame.height !== 1536) throw Error('Expected 4:3 artwork')
const png = frame.asPng()
if (!args.length) {
  const temp = target + '.' + process.pid + '.tmp'
  fs.writeFileSync(temp, png, { flag: 'wx' })
  try { fs.renameSync(temp, target) }
  finally { fs.rmSync(temp, { force: true }) }
}
if (!fs.lstatSync(target).isFile() || !png.equals(fs.readFileSync(target))) {
  throw Error('Rebuild horizon.png from horizon.svg')
}
console.log('Verified horizon.png (2048 × 1536, ' + png.length + ' bytes)')
