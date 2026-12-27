// Disposable, unpaid adapter test. The application container sees only DATABASE_URL.
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { STACK_ADAPTER_REGISTRY, leasedDatabaseEnvironment } from './.upstream/tools/stack-bench/dist/src/stacks/stack-adapters.js'
import { storeOptions } from './.upstream/tools/stack-bench/dist/src/stacks/backends/hirsel-runtime.js'
import { requireLeasedDatabase } from './.upstream/tools/stack-bench/dist/src/stacks/backend-reset-guard.js'
import { waitFor } from './.upstream/tools/stack-bench/dist/src/stacks/lifecycle-readiness.js'
import { ensureDatabase } from './.upstream/tools/stack-bench/dist/commands/agent.js'
import { dbName, loadTrack } from './.upstream/tools/stack-bench/dist/src/composition/tracks.js'

const kit = process.env.HIRSEL_KIT
assert(kit, 'set HIRSEL_KIT to the complete Linux kit')
const adapter = STACK_ADAPTER_REGISTRY.get('hirsel')
const docker = (args, input) => execFileSync('docker', args, {
  encoding: 'utf8', input, stdio: 'pipe', timeout: args[0] === 'build' ? 600000 : 120000,
}).trim()
const base = 'node:22-slim@sha256:f86be15afa9a8277608e141ce2a8aa55d3d9c40845921b8511f4fb7897be2554'
const path = join(import.meta.dirname, '.upstream/tools/stack-bench/appliance')
const controller = readFileSync(join(path, 'Controller.Dockerfile'), 'utf8')
const copyKit = controller.match(/^COPY --from=hirsel .*$/m)[0]
const chmodKit = controller.match(/^RUN chmod -R .*\/opt\/hirsel$/m)[0]
const build = controller.match(/^RUN --network=none \/opt\/hirsel\/hirsel build .*$/m)[0]
const volume = controller.match(/^RUN mkdir -p \/var\/lib\/hirsel\/data .*$/m)[0]
const image = 'stackbench-test-' + randomUUID()
const track = loadTrack('ecommerce')
const database = dbName(track, 0)
const lease = { backend: 'hirsel', track: track.name, runIndex: 0, ownershipToken: randomUUID(),
  resources: { database }, state: 'active' }
const name = image + '-db'
const limits = ['--init', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--cpus=1',
  '--memory=2g', '--memory-swap=2g', '--pids-limit=100']
let id, app, built = false
try {
  docker(['build', '--network=none', '--build-context', 'hirsel=' + kit, '-t', image, '-f', '-',
    join(path, 'hirsel-store')], `FROM ${base}
WORKDIR /src
COPY . .
${copyKit}
${chmodKit}
${build}
RUN mv /hirsel-store /usr/local/bin/hirsel-store
${volume}
`)
  built = true
  id = docker(['run', '-d', ...limits, '--name', name, '--network=none', ...storeOptions(lease),
    image, 'sleep', '240'])
  lease.resources.container = { name, id, owned: true }
  const mount = JSON.parse(docker(['inspect', '--format', '{{json .Mounts}}', id]))
    .find(m => m.Destination === '/var/lib/hirsel/data')
  assert.equal(mount.Type, 'volume')
  assert.equal(mount.Driver, 'local')
  const start = async () => {
    adapter.runtime.recoverDatabase({lease})
    await waitFor(() => adapter.runtime.databaseReady(lease), 10000, 'Store readiness')
  }
  await start()
  const env = leasedDatabaseEnvironment(adapter, { database, lease: {
    ...lease, resources: { ...lease.resources, network: {namespaceContainerId:id} } } })
  app = docker(['run', '-d', ...limits, '--network=container:' + id, '--read-only', '--user=10001:10001',
    '-e', 'DATABASE_URL=' + env.DATABASE_URL, base, 'sleep', '240'])
  const send = (method, version, tables, auth = true) => JSON.parse(docker(['exec', '-i', app, 'node', '-e', `
    const {method,version,tables,auth}=JSON.parse(require('fs').readFileSync(0,'utf8'));
    const url=new URL(process.env.DATABASE_URL);
    const headers={};
    if(auth) headers.authorization='Basic '+Buffer.from(url.username+':'+url.password).toString('base64');
    url.password=url.username='';
    if(version!==undefined)headers['if-match']=JSON.stringify(String(version));
    fetch(url,{method,headers,body:JSON.stringify(tables)}).then(async r=>
      console.log(JSON.stringify({status:r.status,data:await r.json()})));
  `], JSON.stringify({method, version, tables, auth})))
  const read = () => {
    const {status,data}=send('GET')
    assert.equal(status,200)
    return data
  }
  assert.equal(send('GET', undefined, undefined, false).status,403)
  ensureDatabase('hirsel', 0, 6538, track, true, {lease})
  const target = requireLeasedDatabase(lease)
  assert.throws(() => adapter.database.prepare({lease:target, name:'wrong', expectedName:database, wipe:true}),
    /does not match its lease/)
  const input = {lease:target,item:'book',warehouse:'east'}
  const stock = {item_id:1,warehouse_id:2,quantity:7,tag:'preserve'}
  const tables = {item:[{id:1,name:'book',price:'12.30'}], warehouse:[{id:2,name:'east'}],
    stock:[stock], accounts:[{name:'buyer'}]}
  const empty = read()
  assert.deepEqual(empty.tables,{})
  assert.equal(send('PUT',empty.version,{item:[123]}).status,400)
  assert.deepEqual(read(),empty)
  assert.equal(send('PUT',empty.version,tables).status,200)
  assert.equal(send('PUT',empty.version,{stock:[]}).status,412)
  assert(adapter.database.proveUse({lease, marker:'buyer'}).ok)
  assert(!adapter.database.proveUse({lease, marker:'missing'}).ok)
  assert.equal(adapter.databaseRead.getStock(input).quantity,7)
  const totalStock = adapter.databaseRead.getStock({lease:target,item:'book'})
  assert.equal(totalStock.quantity,7)
  assert.equal(Object.hasOwn(totalStock,'warehouse'),false)
  const order = () => adapter.databaseRead.getCheckoutState({...input,account:'buyer',
    storage:{kind:'order-data',cart:true,warehouses:true}})
  assert.throws(order, e => e.orderDataInterface)
  const orders = {order_account:[{id:3,username:'buyer'}], order_cart:[], order_reservation:[],
    order_header:[], order_line:[], order_allocation:[]}
  assert.equal(send('PUT',read().version,orders).status,200)
  assert.equal(send('PUT',read().version,{stock:[stock,stock]}).status,200)
  assert.throws(() => adapter.databaseRead.getStock(input), e => e.stockInterfaceInvalid)
  assert.throws(() => adapter.databaseWrite.setStock({...input,quantity:9}), e => e.stockInterfaceInvalid)
  assert.deepEqual(read().tables.stock,[stock,stock])
  assert.equal(send('PUT',read().version,{stock:[stock]}).status,200)
  assert.equal(adapter.databaseWrite.setStock({...input,quantity:4}).quantity,4)
  assert.deepEqual(read().tables.stock,[{...stock,quantity:4}])
  assert.equal(order().state.priceMinor,1230)
  assert.equal(order().state.stock[0].quantity,4)
  assert.equal(docker(['exec',id,...adapter.runtime.drainCommand(lease,database)]),'0')
  // Stop the disposable namespace. The original lease is never reused in a campaign.
  docker(['rm','-f',app])
  app = null
  docker(['restart','--time=0',id])
  await start()
  assert.equal(adapter.databaseRead.getStock(input).quantity,4)
  assert.equal(order().state.stock[0].quantity,4)
  const cli = docker(['run','--rm','--network=none',...limits,'--user=10001:10001',
    '--mount','type=volume,source='+mount.Name+',target=/data,readonly',
    image,'/opt/hirsel/hirsel','store','rows','/data','stock','--json'])
  assert.deepEqual(JSON.parse(cli).result.rows.map(row=>JSON.parse(row.value)),[{...stock,quantity:4}])
  assert.throws(()=>adapter.databaseRead.getStock({...input,item:'missing'}), e=>e.missingRow==='item')
  const stale = {resources:{...target.resources,container:{name,id:'0'.repeat(64)}}}
  assert.throws(()=>adapter.databaseRead.getStock({...input,lease:stale}),/changed after lease creation/)
  ensureDatabase('hirsel',0,6538,track,true,{lease})
  assert(!adapter.database.proveUse({lease,marker:'buyer'}).ok)
  console.log('Native Directory Store: isolated client, auth, CAS, malformed writes, stock ambiguity, order, drain, restart, CLI readback, stale lease and reset passed')
} catch(error) {
  if(id) console.error(docker(['exec',id,'cat','/tmp/hirsel-store.log']).slice(-500))
  console.error((error.stderr?.toString().trim() || error.stdout?.toString().trim() || error.stack || String(error)).slice(-1200))
  process.exitCode = 1
} finally {
  if(app) docker(['rm','-f',app])
  if(id) docker(['rm','-fv',id])
  if(built) docker(['image','rm',image])
}
