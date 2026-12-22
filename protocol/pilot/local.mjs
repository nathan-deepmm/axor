// Local-only harness. No wallet, .env, fork, persistent chain, DNS or public RPC.
import {spawn} from 'node:child_process';
import {once} from 'node:events';
import {readFileSync, readdirSync} from 'node:fs';
import assert from 'node:assert/strict';
import {ContractFactory, JsonRpcProvider, MaxUint256} from 'ethers';
import solc from 'solc';

export const read = file => readFileSync(file, 'utf8');
export function compile() {
  const sources = Object.fromEntries(readdirSync('contracts').filter(f => f.endsWith('.sol'))
    .map(f => [`contracts/${f}`, {content: read(`contracts/${f}`)}]));
  const settings = {optimizer: {enabled: true, runs: 200}, viaIR: true, evmVersion: 'cancun',
    outputSelection: {'*': {'*': ['abi', 'evm.bytecode.object', 'evm.deployedBytecode.object']}}};
  const out = JSON.parse(solc.compile(JSON.stringify({language:'Solidity', sources, settings}), {
    import: name => name.startsWith('@openzeppelin/contracts/') && !name.includes('..')
      ? {contents: read(`node_modules/${name}`)} : {error:`Unexpected import: ${name}`}
  }));
  for (const issue of out.errors ?? []) console.error(issue.formattedMessage);
  assert(!out.errors?.length, 'Compiler diagnostic');
  const artifacts = {};
  for (const file of Object.keys(sources)) {
    for (const [name, item] of Object.entries(out.contracts[file])) {
      if (!item.evm.bytecode.object) continue;
      const size = item.evm.deployedBytecode.object.length / 2;
      assert(size <= 24576, name);
      artifacts[name] = {abi:item.abi, bytecode:item.evm.bytecode.object, size};
    }
  }
  console.log('solc', solc.version(), 'runtime bytes:', Object.entries(artifacts).map(([k,v])=>`${k}=${v.size}`).join(' '));
  return artifacts;
}

export async function tx(promise) {
  const sent = await promise;
  // Automining may finish between ethers' initial receipt read and its block
  // subscription. Poll the exact hash; never resubmit a transaction on a miss.
  for (let i = 0; i < 300; ++i) {
    const receipt = await sent.provider.getTransactionReceipt(sent.hash);
    if (receipt) {
      assert.equal(receipt.hash, sent.hash);
      assert.equal(receipt.status, 1, `Reverted ${sent.hash} (${sent.data.slice(0,10)})`);
      return receipt;
    }
    await new Promise(resolve => setTimeout(resolve, 20));
  }
  throw Error(`No local receipt for ${sent.hash} (${sent.data.slice(0,10)})`);
}
export const expectFail = async fn => assert.rejects(fn, e => e.code === 'CALL_EXCEPTION' && !!e.data);
export const gas = {gasLimit: 14_000_000};
export const proof = '0x' + '01'.repeat(32);

async function startNode(child) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(Error('Anvil startup timeout')), 10000);
    let buf = '';
    child.once('error', reject);
    child.once('exit', () => { clearTimeout(timer); reject(Error('Anvil exited before listening')); });
    child.stdout.on('data', chunk => {
      buf = (buf + chunk).slice(-2048);
      const m = buf.match(/Listening on 127\.0\.0\.1:(\d+)\s/);
      if (m) { clearTimeout(timer); resolve(`http://127.0.0.1:${m[1]}`); }
    });
  });
}

export async function runLocal(artifacts, main) {
  const child = spawn('node_modules/.bin/anvil', ['--host','127.0.0.1','--port','0','--no-cors',
    '--chain-id','31337','--accounts','40','--hardfork','cancun','--timestamp','1800000000'],
    {stdio:['ignore','pipe','ignore'], env:{PATH:process.env.PATH, NO_COLOR:'1'}});
  let provider;
  try {
    const url = await startNode(child);
    provider = new JsonRpcProvider(url, 31337, {cacheTimeout:-1, batchStallTime:1, pollingInterval:20});
    assert.equal(await provider.send('eth_chainId', []), '0x7a69');
    const users = await provider.listAccounts();
    const now = async () => Number((await provider.send('eth_getBlockByNumber',['latest',false])).timestamp);
    const at = timestamp => provider.send('evm_setNextBlockTimestamp', [Number(timestamp)]);
    const mine = async timestamp => { await at(timestamp); await provider.send('evm_mine', []); };
    const deploy = async (name, ...args) => {
      const {abi,bytecode} = typeof name === 'string' ? artifacts[name] : name;
      const instance = await new ContractFactory(abi, '0x'+bytecode, users[0]).deploy(...args);
      await tx(instance.deploymentTransaction());
      return instance;
    };
    const asset = await deploy('TestAsset');
    await tx(asset.mint(users.map(u => u.address), 10n**32n));
    const source = users[38], relay = users[39];
    const base = {users, provider, now, at, mine, deploy, asset, source, relay, tx, expectFail};
    const fresh = async (params = {}, n = 9) => {
      const cfg = {step:400, rounds:6, fee:0, shortBps:10000, eventMax:0, ...params};
      cfg.start ??= await now() + cfg.step + 2000;
      const {start,step,rounds,fee,shortBps,eventMax} = cfg;
      const market = await deploy('LocalMarket', asset.target, source.address, start,step,rounds,fee,shortBps,eventMax);
      for (const u of users.slice(0,n+1)) await tx(asset.connect(u).approve(market.target, MaxUint256));
      if (fee) await tx(market.fund());
      const time = k => start + (k-1)*step;
      const mark = async (k,p,delay=0) => {
        await at(time(k)+delay);
        return tx(market.connect(source).mark(k,time(k),p,gas));
      };
      const advance = (k,caller=relay) => tx(market.connect(caller).advance(k,gas));
      const tick = async (k,p) => { await mark(k,p); return advance(k); };
      return {...base,cfg,market,time,mark,advance,tick};
    };
    await main({...base,fresh});
  } finally {
    provider?.destroy();
    if (child.pid && child.exitCode === null && !child.signalCode) {
      const closed = once(child,'exit'); child.kill('SIGTERM'); await closed;
    }
  }
}
