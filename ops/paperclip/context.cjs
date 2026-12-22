// Hosted Linux only. Run in an isolated, network-disabled, ephemeral worker.
// node context.cjs <repository> <new-private-directory> from a pinned full checkout.
// Requires Git and a reviewed Graphify installation on the runner PATH.
'use strict';
const targets = {
  'pulseai-core': ['489a1e97f3353146eb90a2dfc90f15b766a82511', 'CaptureAdmission', 'GapRepair']
};
const roots = {
  'pulseai-core': ['backend/', 'frontend/src/', 'tests/']
};
function select(repo, head, entries) {
  if (!Object.hasOwn(targets, repo) || targets[repo][0] !== head) throw Error('Unapproved revision');
  const files = entries.filter(e => /^100(644|755)$/.test(e.mode)
    && roots[repo].some(prefix => e.name.startsWith(prefix))
    && /^[A-Za-z0-9_@()[\] .\/-]+\.(py|js|ts|tsx|jsx|c|cpp|h|ino)$/.test(e.name)
    && !e.name.split('/').some(x => !x || x.startsWith('.') ||
      /^(vendor|node_modules|dist|build|secrets?|credentials?|keys?|data|datasets?|exports?|patient_records|uploads|models|generated)$/i.test(x))
    && !/(credential|secret|auth[-_]?token|api[-_]?key|password|patient[-_]?data|private[-_]?key|\.min\.)/i.test(e.name));
  if (!files.length) throw Error('No source');
  return files;
}
function compact(symbol, raw, sources) {
  if (/^(?:error|no match|not found|ambiguous)/im.test(raw)) throw Error('Unusable context');
  const rows = [];
  for (const line of raw.split('\n')) {
    const m = /^NODE ([a-zA-Z_][a-zA-Z_0-9.]{0,45})(?:\(\))? +\[src=([A-Za-z0-9_./-]+) loc=(L[0-9]+)(?=\s|\])/.exec(line);
    if (!m || m[2].startsWith('/') || m[2].split('/').includes('..')) continue;
    const count = sources.get(m[2]);
    const lineNo = Number(m[3].slice(1));
    if (!count || lineNo < 1 || lineNo > count) continue;
    const item = m[1]+' '+m[2]+':'+m[3];
    if (!rows.includes(item)) rows.push(item);
  }
  const anchor = row => {
    const [name, file] = row.split(' ');
    return name.split('.').pop() === symbol;
  };
  rows.sort((a,b)=>Number(anchor(b))-Number(anchor(a)));
  if (!rows.length || !anchor(rows[0])) throw Error('No anchor for '+symbol);
  let answer = '';
  for (const row of rows) if (answer.length+row.length+1<=600) answer+=row+'\n';
  if (!answer || !anchor(answer.split('\n')[0])) throw Error('Oversized anchor');
  return {symbol,answer};
}
function run(repo, dest) {
  const fs = require('node:fs'), path = require('node:path');
  const exec = require('node:child_process').execFileSync;
  const root = path.resolve(dest);
  if (root === process.cwd() || root.startsWith(process.cwd() + '/')) throw Error('Use a separate private directory');
  process.umask(0o077);
  const opt = {env:{PATH:process.env.PATH, HOME:root, GIT_CONFIG_NOSYSTEM:'1',
    GIT_NO_REPLACE_OBJECTS:'1', GIT_TERMINAL_PROMPT:'0', GIT_ALLOW_PROTOCOL:'', LANG:'C.UTF-8'},
    timeout:180000, maxBuffer:16777216, stdio:['ignore','pipe','pipe']};
  const git = (...args) => exec('git',args,opt);
  const head = git('rev-parse','HEAD').toString().trim();
  const entries = git('ls-tree','-rz',head).toString().split('\0').filter(Boolean).map(line=>{
    const [meta,...rest] = line.split('\t');
    const [mode,,oid] = meta.split(' ');
    return {mode,oid,name:rest.join('\t')};
  });
  const files = select(repo,head,entries);
  fs.mkdirSync(root,{mode:0o700});
  const cwd = path.join(root,'src');
  fs.mkdirSync(cwd);
  const sources = new Map();
  for (const f of files) {
    const out = path.join(cwd,f.name);
    fs.mkdirSync(path.dirname(out),{recursive:true});
    const source = git('cat-file','blob',f.oid);
    if (source.includes(0) || /-----BEGIN [A-Z ]*PRIVATE KEY-----|(?:api[_-]?key|password|access[_-]?token)\s*[:=]\s*["'][^"']{12,}/i.test(source.toString())) {
      throw Error('Source requires private review');
    }
    const lines = source.toString().split('\n');
    sources.set(f.name,lines.length - Number(lines.at(-1) === ''));
    fs.writeFileSync(out,source,{flag:'wx'});
  }
  const graphify = (...args)=>exec('graphify',args,{...opt,cwd}).toString();
  graphify('update','.');
  const graph = JSON.parse(fs.readFileSync(path.join(cwd,'graphify-out','graph.json'),'utf8'));
  if (!Array.isArray(graph.nodes) || !graph.nodes.length) throw Error('Empty graph');
  const contexts = targets[repo].slice(1).map(symbol=>{
    const answer = graphify('query',symbol,'--budget','600','--depth','1').trim();
    return compact(symbol,answer,sources);
  });
  fs.writeFileSync(path.join(root,'context.json'),JSON.stringify({repo,head,files:files.length,
    nodes:graph.nodes.length,contexts},null,2),{flag:'wx'});
  console.log(repo,head,files.length,graph.nodes.length);
}
// Project-specific input for a hosted dispatcher. No credentials or automatic dispatch.
// Run this file from a separate, clean checkout at plan.sourceRevision.
// --plan prints the roster without touching Git or contacting providers.
const plan = {
  "repository": "Gokzz-glitch/pulseai-core",
  "sourceRevision": "489a1e97f3353146eb90a2dfc90f15b766a82511",
  "execution": "unbound",
  "provider": "Codex",
  "target": "Google Cloud",
  "scenario": "Use synthetic generations 1 and 2. Send sequences 10 and 12, malformed disconnect, reconnect and delayed old sequence 11. Verify stale data never reaches storage or display and ADC readiness resets.",
  "roles": [
    {
      "id": "pulseai-core/builders/1",
      "team": "builders",
      "assignment": "ADC readiness",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/2",
      "team": "builders",
      "assignment": "generation isolation",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/3",
      "team": "builders",
      "assignment": "gap repair",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/4",
      "team": "builders",
      "assignment": "sample ordering",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/5",
      "team": "builders",
      "assignment": "waveform rendering",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/6",
      "team": "builders",
      "assignment": "transport recovery",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/7",
      "team": "builders",
      "assignment": "sampling integrity",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/8",
      "team": "builders",
      "assignment": "device state",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/9",
      "team": "builders",
      "assignment": "retention",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/10",
      "team": "builders",
      "assignment": "audit evidence",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/11",
      "team": "builders",
      "assignment": "offline synchronization",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/builders/12",
      "team": "builders",
      "assignment": "synthetic fixtures",
      "deliverable": "Propose a scoped patch with a failing regression and passing rerun. No self approval."
    },
    {
      "id": "pulseai-core/product-review/1",
      "team": "product-review",
      "assignment": "first use",
      "deliverable": "Use the product in hosted staging. Record reproducible steps, expected and actual results, severity and redacted evidence."
    },
    {
      "id": "pulseai-core/product-review/2",
      "team": "product-review",
      "assignment": "accessibility",
      "deliverable": "Use the product in hosted staging. Record reproducible steps, expected and actual results, severity and redacted evidence."
    },
    {
      "id": "pulseai-core/product-review/3",
      "team": "product-review",
      "assignment": "mobile layout",
      "deliverable": "Use the product in hosted staging. Record reproducible steps, expected and actual results, severity and redacted evidence."
    },
    {
      "id": "pulseai-core/product-review/4",
      "team": "product-review",
      "assignment": "offline experience",
      "deliverable": "Use the product in hosted staging. Record reproducible steps, expected and actual results, severity and redacted evidence."
    },
    {
      "id": "pulseai-core/product-review/5",
      "team": "product-review",
      "assignment": "error clarity",
      "deliverable": "Use the product in hosted staging. Record reproducible steps, expected and actual results, severity and redacted evidence."
    },
    {
      "id": "pulseai-core/product-review/6",
      "team": "product-review",
      "assignment": "recovery flow",
      "deliverable": "Use the product in hosted staging. Record reproducible steps, expected and actual results, severity and redacted evidence."
    },
    {
      "id": "pulseai-core/failure-testing/1",
      "team": "failure-testing",
      "assignment": "missing inputs",
      "deliverable": "Use synthetic fixtures in isolated staging. Supply minimal reproducer, failure impact and passing criterion."
    },
    {
      "id": "pulseai-core/failure-testing/2",
      "team": "failure-testing",
      "assignment": "stale state",
      "deliverable": "Use synthetic fixtures in isolated staging. Supply minimal reproducer, failure impact and passing criterion."
    },
    {
      "id": "pulseai-core/failure-testing/3",
      "team": "failure-testing",
      "assignment": "interrupted connection",
      "deliverable": "Use synthetic fixtures in isolated staging. Supply minimal reproducer, failure impact and passing criterion."
    },
    {
      "id": "pulseai-core/failure-testing/4",
      "team": "failure-testing",
      "assignment": "resource limits",
      "deliverable": "Use synthetic fixtures in isolated staging. Supply minimal reproducer, failure impact and passing criterion."
    },
    {
      "id": "pulseai-core/failure-testing/5",
      "team": "failure-testing",
      "assignment": "concurrent updates",
      "deliverable": "Use synthetic fixtures in isolated staging. Supply minimal reproducer, failure impact and passing criterion."
    },
    {
      "id": "pulseai-core/failure-testing/6",
      "team": "failure-testing",
      "assignment": "invalid units or dimensions",
      "deliverable": "Use synthetic fixtures in isolated staging. Supply minimal reproducer, failure impact and passing criterion."
    },
    {
      "id": "pulseai-core/failure-testing/7",
      "team": "failure-testing",
      "assignment": "restart recovery",
      "deliverable": "Use synthetic fixtures in isolated staging. Supply minimal reproducer, failure impact and passing criterion."
    },
    {
      "id": "pulseai-core/improvement/1",
      "team": "improvement",
      "assignment": "triage",
      "deliverable": "Convert substantiated findings into a ranked builder ticket with a measurable acceptance test."
    },
    {
      "id": "pulseai-core/improvement/2",
      "team": "improvement",
      "assignment": "root cause",
      "deliverable": "Convert substantiated findings into a ranked builder ticket with a measurable acceptance test."
    },
    {
      "id": "pulseai-core/improvement/3",
      "team": "improvement",
      "assignment": "design alternatives",
      "deliverable": "Convert substantiated findings into a ranked builder ticket with a measurable acceptance test."
    },
    {
      "id": "pulseai-core/improvement/4",
      "team": "improvement",
      "assignment": "fix priorities",
      "deliverable": "Convert substantiated findings into a ranked builder ticket with a measurable acceptance test."
    },
    {
      "id": "pulseai-core/improvement/5",
      "team": "improvement",
      "assignment": "acceptance tests",
      "deliverable": "Convert substantiated findings into a ranked builder ticket with a measurable acceptance test."
    },
    {
      "id": "pulseai-core/patent-documentation/1",
      "team": "patent-documentation",
      "assignment": "prior art",
      "deliverable": "Prepare confidential evidence with sources and uncertainties. No filing, publication or legal conclusions."
    },
    {
      "id": "pulseai-core/patent-documentation/2",
      "team": "patent-documentation",
      "assignment": "inventor evidence",
      "deliverable": "Prepare confidential evidence with sources and uncertainties. No filing, publication or legal conclusions."
    },
    {
      "id": "pulseai-core/patent-documentation/3",
      "team": "patent-documentation",
      "assignment": "technical drawings",
      "deliverable": "Prepare confidential evidence with sources and uncertainties. No filing, publication or legal conclusions."
    },
    {
      "id": "pulseai-core/patent-documentation/4",
      "team": "patent-documentation",
      "assignment": "claim support",
      "deliverable": "Prepare confidential evidence with sources and uncertainties. No filing, publication or legal conclusions."
    },
    {
      "id": "pulseai-core/patent-documentation/5",
      "team": "patent-documentation",
      "assignment": "experiment records",
      "deliverable": "Prepare confidential evidence with sources and uncertainties. No filing, publication or legal conclusions."
    },
    {
      "id": "pulseai-core/organization/1",
      "team": "organization",
      "assignment": "queue ownership",
      "deliverable": "Verify evidence, independent review and unresolved risks. Maintain a private decision record. No release authority."
    },
    {
      "id": "pulseai-core/organization/2",
      "team": "organization",
      "assignment": "cloud costs",
      "deliverable": "Verify evidence, independent review and unresolved risks. Maintain a private decision record. No release authority."
    },
    {
      "id": "pulseai-core/organization/3",
      "team": "organization",
      "assignment": "Graphify context",
      "deliverable": "Verify evidence, independent review and unresolved risks. Maintain a private decision record. No release authority."
    },
    {
      "id": "pulseai-core/organization/4",
      "team": "organization",
      "assignment": "backup verification",
      "deliverable": "Verify evidence, independent review and unresolved risks. Maintain a private decision record. No release authority."
    },
    {
      "id": "pulseai-core/organization/5",
      "team": "organization",
      "assignment": "release audit",
      "deliverable": "Verify evidence, independent review and unresolved risks. Maintain a private decision record. No release authority."
    }
  ]
};
if (require.main === module) {
  if (process.argv[2] === '--plan') console.log(JSON.stringify(plan));
  else {
    if (process.argv[2] !== "pulseai-core" || !process.argv[3]) throw Error('Expected repository name and new output directory');
    run(process.argv[2],process.argv[3]);
  }
}
module.exports = {plan, compact, select};