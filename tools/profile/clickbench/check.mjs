// Run the actual explorer code against the exported files. The DOM stub checks
// data flow and the contents of views. It makes no claims about browser layout.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { createContext, runInContext } from 'node:vm';
import { gunzipSync } from 'node:zlib';

const dir = process.argv[2];
const bytes = name => readFileSync(join(dir, name));
const html = bytes('index.html').toString('utf8');
const template = readFileSync(new URL('./explorer.html', import.meta.url), 'utf8');
const part = name => html.split('id="' + name + '">')[1].split('</script>')[0];
const first = part('first'), data = part('data');
assert.equal(html, template.replace('<!--BENCH_FIRST-->', () => first).replace('<!--BENCH_DATA-->', () => data));
const raw = bytes('study.json');
assert(gunzipSync(Buffer.from(data, 'base64')).equals(raw), 'embedded and standalone study differ');

const nodes = new Map();
const document = {
  getElementById(id) {
    if (!nodes.has(id)) nodes.set(id, {textContent: ({first, data})[id], addEventListener() {}, setAttribute() {}});
    return nodes.get(id);
  },
  querySelector() { return {hidden:false}; }
};
const context = createContext({document, Blob, Response, DecompressionStream, atob, console, assert});
const script = template.split('<script>\n')[1].split('</script>')[0];
await runInContext(script, context);
assert.equal(nodes.get('app').inert, false, nodes.get('context').textContent);
assert.equal(runInContext('sourceJson', context), raw.toString('utf8'));
const views = runInContext('(' + checkViews.toString() + ')()', context);
console.log('Verified the embedded study, paired estimates and ' + views + ' rendered views.');

function checkViews() {
  const fixture = {pairs: [[9,4],[1,2],[6,10]].map(([h,d]) => ({rows:[[1,h,d]]}))};
  const result = summary(fixture,rows(fixture),'ns',null);
  assert.equal(result.ratio,0.6);
  assert.equal(result.h,6);
  assert.equal(result.d,4);
  assert.equal(med([8,1,3,7]),5);
  assert.equal(med([null,1]),null);
  assert.equal(divide(1,0),null);
  assert.deepEqual(JSON.parse($('first').textContent).runs[0].pairs,runs[0].pairs);
  let count = 0;
  function verify(view) {
    assert(view.length > 0);
    assert.doesNotMatch(view, /(?:>\s*|width:)(?:NaN|undefined|[+-]?Infinity)(?:<|%|\s)/);
    count++;
  }
  for (const [i,r] of runs.entries()) {
    selectRun(i);
    state.tab='queries';
    for (const m of fields(r)) {
      state.metric=m;
      for (const base of [-1,...comparisonOptions(r).map(([id])=>id)]) {
        state.base=base;
        draw();
        verify($('totals').innerHTML);
        verify($('listing').innerHTML);
      }
      state.base=-1;
    }
    state.metric='ns';
    verify(evidence(r));
    if (hasProfiles(r)) {
      for (const mode of portable(r)?['library','function']:['library','function','site']) {
        state.group=mode;
        for (const e of ['cycles','instructions']) {
          state.event=e;
          verify(functionsPage(r));
        }
      }
    }
    for (const x of rows(r)) {
      state.query=x.q;
      for (const pass of x.profile?.refined ? ['primary','refined'] : ['primary']) {
        state.pass=pass;
        for (const detail of ['observations','cpu','resources','code','costs']) {
          state.detail=detail;
          verify(drill(r));
        }
      }
    }
  }
  for (const i of tables.keys()) {
    state.build=i;
    for (const phase of ['first','warm','edit']) {
      state.phase=phase;
      verify(buildView());
    }
  }
  return count;
}
