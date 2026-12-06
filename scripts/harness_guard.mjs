#!/usr/bin/env node
/**
 * harness_guard.mjs - HARNESS :3080 port guard (hardened 2026-09-15)
 *
 * Why: a DSH Desktop / default-DSH_HOME instance also listens on :3080 but has no
 * dsq-quant-bridge plugin -> /quant/agents 404, which breaks the whole console
 * (sessions / commands / live run feed / skills+presets).
 *
 * Runs before every HARNESS start:
 *   . bridge ready            -> exit 3 (reuse; caller must NOT start another)
 *   . port free               -> exit 0 (safe to start the project HARNESS)
 *   . held by a node w/o bridge -> terminate it, wait for release, exit 0
 *   . held by non-node / can't free -> exit 1 (caller backs off, no EADDRINUSE spin)
 *
 * Occupancy is checked with a TCP connect (never "assume free because netstat failed").
 * Only node processes are terminated.
 * Usage: node scripts/harness_guard.mjs [--port 3080]
 */
import http from 'node:http'
import net from 'node:net'
import { execFileSync } from 'node:child_process'

const argv = process.argv.slice(2)
function opt(name, def) {
  const i = argv.indexOf(name)
  return i >= 0 && argv[i + 1] ? argv[i + 1] : def
}
const PORT = parseInt(opt('--port', '3080'), 10) || 3080

function portOccupied(timeoutMs = 1200) {
  return new Promise((resolve) => {
    const sock = net.connect({ host: '127.0.0.1', port: PORT })
    let done = false
    const finish = (v) => { if (done) return; done = true; try { sock.destroy() } catch (e) {}; resolve(v) }
    sock.setTimeout(timeoutMs, () => finish(false))
    sock.on('connect', () => finish(true))
    sock.on('error', () => finish(false))
  })
}

function httpStatus(path, timeoutMs = 2500) {
  return new Promise((resolve) => {
    const req = http.get({ host: '127.0.0.1', port: PORT, path, timeout: timeoutMs }, (res) => {
      res.resume()
      resolve(res.statusCode || 0)
    })
    req.on('timeout', () => { req.destroy(); resolve(0) })
    req.on('error', () => resolve(0))
  })
}

async function bridgeReady() {
  const code = await httpStatus('/quant/agents')
  return code >= 200 && code < 300
}

function run(cmd, args, timeout) {
  try {
    return execFileSync(cmd, args, { encoding: 'utf8', windowsHide: true, timeout: timeout || 8000 })
  } catch (e) {
    return null
  }
}

function listenersOnPort(port) {
  const out = []
  const variants = [
    () => run('netstat', ['-ano']),
    () => run('cmd', ['/c', 'netstat -ano']),
    () => run('powershell', ['-NoProfile', '-Command', 'netstat -ano']),
  ]
  for (const v of variants) {
    const txt = v()
    if (!txt) continue
    for (const line of txt.split(/\r?\n/)) {
      if (!line.includes(':' + port) || !/LISTENING/i.test(line)) continue
      const m = line.trim().match(/(\d+)\s*$/)
      if (m) out.push(parseInt(m[1], 10))
    }
    if (out.length) break
  }
  return Array.from(new Set(out))
}

function procName(pid) {
  const variants = [
    () => run('tasklist', ['/FI', 'PID eq ' + pid, '/FO', 'CSV', '/NH']),
    () => run('cmd', ['/c', 'tasklist /FI "PID eq ' + pid + '" /FO CSV /NH']),
    () => run('powershell', ['-NoProfile', '-Command', '(Get-Process -Id ' + pid + ').ProcessName']),
  ]
  for (const v of variants) {
    const t = v()
    if (!t) continue
    const m = t.match(/^"?([A-Za-z0-9_.-]+)/m)
    if (m) return m[1].toLowerCase()
  }
  return ''
}

function killPid(pid) {
  const variants = [
    () => run('taskkill', ['/PID', String(pid), '/T', '/F'], 15000),
    () => run('cmd', ['/c', 'taskkill /PID ' + pid + ' /T /F'], 15000),
    () => run('powershell', ['-NoProfile', '-Command', 'Stop-Process -Id ' + pid + ' -Force'], 15000),
  ]
  for (const v of variants) {
    if (v() !== null) return true
  }
  return false
}

if (await bridgeReady()) {
  console.log('[harness-guard] bridge ready on :' + PORT + ' -> reuse existing instance')
  process.exit(3)
}

if (!(await portOccupied())) {
  console.log('[harness-guard] :' + PORT + ' free -> start')
  process.exit(0)
}

const pids = listenersOnPort(PORT)
if (!pids.length) {
  console.error('[harness-guard] :' + PORT + ' is occupied but the owning PID could not be identified; refuse to start')
  process.exit(1)
}
for (const pid of pids) {
  const name = procName(pid)
  if (!/^node(\.exe)?$/.test(name)) {
    console.error('[harness-guard] :' + PORT + ' held by pid=' + pid + ' (' + (name || 'unknown') +
      ') without bridge; refuse to kill a non-node process')
    process.exit(1)
  }
  console.log('[harness-guard] :' + PORT + ' held by node pid=' + pid + ' without bridge -> taking over')
  killPid(pid)
}

for (let i = 0; i < 30; i++) {
  if (await bridgeReady()) {
    console.log('[harness-guard] bridge became ready while waiting -> reuse')
    process.exit(3)
  }
  if (!(await portOccupied())) {
    console.log('[harness-guard] :' + PORT + ' freed -> start')
    process.exit(0)
  }
  const again = listenersOnPort(PORT)
  for (const pid of again) {
    if (/^node(\.exe)?$/.test(procName(pid))) killPid(pid)
  }
  await new Promise((r) => setTimeout(r, 500))
}

console.error('[harness-guard] WARN: could not free :' + PORT)
process.exit(1)
