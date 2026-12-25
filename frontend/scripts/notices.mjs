// Writes public/licences.txt: the licence texts of other people's work that the dashboard sends to a browser.
//
//   npm run notices               after a package change: write the file, then commit it
//   npm run notices -- --check    fail when the file is not what this script would write now
//
// Why: the MIT, ISC and font licences allow the use on the condition that their text travels with the work. The
// build strips every licence comment from the scripts, so until 25 Dec 2026 the dashboard sent none.
//
// The list comes from the build itself: Vite says which files went into each script, style sheet and font.
import { existsSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { build } from 'vite';

const OUT = 'public/licences.txt';
const ALLOWED = ['0BSD', 'Apache-2.0', 'BSD-2-Clause', 'BSD-3-Clause', 'ISC', 'MIT', 'OFL-1.1'];
// Packages that forget their own licence text.
const TEXT = { '@react-three/fiber': 'scripts/licences/react-three-fiber.txt' };
// Code of others that a package carries inside its own files. No list names it, so it was read by hand; the version
// makes an update ask for that again.
const INSIDE = {
    '@react-three/fiber': ['9.8.2', { 'react-reconciler': ['MIT', 'node_modules/react/LICENSE'] }],
    '@react-three/drei': ['10.7.9', { 'webgl-noise': ['MIT', 'scripts/licences/glsl-noise.txt'] }],
    three: ['0.180.0', { earcut: ['ISC', 'scripts/licences/earcut.txt'] }],
    'chart.js': ['4.6.3', { "Robert Penner's easing equations": ['MIT', 'scripts/licences/penner-easing.txt'] }],
};
const PACK = '../backend/replay_data/cinc2017-replay-pack.json';

const problems = [];
const read = (file) => readFileSync(file, 'utf8').replaceAll('\r\n', '\n').trim();

const sent = new Set();
for (const file of (await build({ logLevel: 'warn', build: { write: false } })).output) {
    for (const id of [...Object.keys(file.modules ?? {}), ...(file.originalFileNames ?? [])]) {
        const path = id.split('node_modules/').at(-1);
        if (path !== id) sent.add(path.match(/^(?:@[^/]+\/)?[^/]+/)[0]);
        else if (id.startsWith('\0')) sent.add(id.match(/^\0([^/]+)/)[1]);   // the build tools' own small helpers
    }
}

const entries = [];
for (const name of [...sent].sort()) {
    const folder = `node_modules/${name}/`;
    if (!existsSync(`${folder}package.json`)) { problems.push(`the build sends "${name}", which is not a package`); continue; }
    const { version, license } = JSON.parse(readFileSync(`${folder}package.json`, 'utf8'));
    const file = TEXT[name] ?? folder + readdirSync(folder).find((entry) => /^licen[cs]e(\.|$)/i.test(entry));
    if (!existsSync(file)) { problems.push(`${name} has no licence text: put it into scripts/licences and name it in TEXT`); continue; }
    if (!ALLOWED.includes(license)) problems.push(`${name}: ${license} is not in ALLOWED, read it first`);
    // Vite's file goes on with the licences of what the build tool itself contains; none of that reaches a browser.
    entries.push([`${name} ${version}`, license, read(file).split('\n# Licenses of bundled dependencies')[0].trim()]);
    if (!(name in INSIDE)) continue;
    const [readAt, parts] = INSIDE[name];
    if (readAt !== version) problems.push(`${name} is now ${version}: read which code of others is in it, then set the version in INSIDE`);
    for (const [part, [licence, text]] of Object.entries(parts)) entries.push([`${part}, inside ${name}`, licence, read(text)]);
}
for (const name of Object.keys(INSIDE)) if (!sent.has(name)) problems.push(`${name} is no longer sent, take it out of INSIDE`);

const pack = JSON.parse(readFileSync(PACK, 'utf8'));
const rule = '='.repeat(80);
const text = [
    'The PULSEAI dashboard is built with the work of others listed below. Each part keeps its own licence.',
    ...entries.map(([title, licence, words]) => `${rule}\n${title} (${licence})\n${rule}\n\n${words}`),
    `${rule}\nECG recordings of the replay demo (${pack.licence})\n${rule}\n\n`
    + `Contains information from "${pack.source}", which is made\navailable under the ${pack.licence}:\nhttps://opendatacommons.org/licenses/by/1-0/\n`
    + `${pack.source_url}\n\n${pack.attribution.join('\n\n')}`,
].join('\n\n') + '\n';

if (!process.argv.includes('--check')) writeFileSync(OUT, text);
else if (!existsSync(OUT) || readFileSync(OUT, 'utf8') !== text) problems.push(`${OUT} is out of date: npm run notices`);

for (const problem of problems) console.error(`FAIL  ${problem}`);
if (!problems.length) console.log(`${OUT}: ${entries.length} licence texts, ${sent.size} packages in the build`);
process.exitCode = problems.length ? 1 : 0;
