// Offline fixture test, never loaded by Flutter or the Web site.
'use strict';
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '../../../work');
const desk = fs.readFileSync(path.join(root, 'desk.js'), 'utf8');
const decisions = fs.readFileSync(path.join(root, 'decisions.js'), 'utf8');
const context = vm.createContext({ window: {} });
const part = (start, end) => {
  const from = desk.indexOf(start);
  const to = desk.indexOf(end, from);
  if (from < 0 || to < 0) throw Error('Review Web aggregation boundaries');
  return desk.slice(from, to);
};
// Expose the Web page's pure functions to tests without editing deployed scripts.
vm.runInContext(
  'const ok=Number.isFinite;\n' + part('const sum=', 'const ratio=') +
  part('const ratio=', 'const between=') + part('const aggregate=', 'const slice=') +
  '\nthis.aggregate = aggregate;', context);
vm.runInContext(decisions.replace('return {mount}', 'return {mount,priority,rank}'),context);
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const {priority,rank} = context.window.DecisionDesk;
const selected = priority(input.cards.sort(rank)).map(c => [c.shop,c.id]);
const money = input.periods.map(days => {
  const totals = context.aggregate(days);
  return [totals.profit, totals.income, totals.gmv];
});
process.stdout.write(JSON.stringify({selected,money}));
