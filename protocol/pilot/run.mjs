import assert from 'node:assert/strict';
import {compile,runLocal,tx,gas,expectFail,proof,read} from './local.mjs';
import {testLedger,testBoundaries,testAuctions,staggered} from './check.mjs';
import {testVault} from './vault-tests.mjs';
import {testPair,testFlowClock,fullQueues,holderScale} from './pool.mjs';

const used = receipt => Number(receipt.gasUsed);
async function priceBooks(bench) {
  const byShape = {};
  for(const shape of ['staggered','tied','miss']) {
    console.log('Matcher receipts:',shape);
    const rows = {};
    for(const n of [2,8,16,32,64,128]) {
      const book = staggered(n).map(([bid,p,i,q])=>[bid,
        shape==='staggered' ? p : shape==='tied' ? 0 : bid ? -1 : 1,i,q]);
      const row={};
      for(const method of ['tree','volume','scan']) {
        const [fills,rate,matched] = await bench[method](book);
        assert.deepEqual(Array.from(fills),book.map(x=>shape==='miss'?0n:BigInt(x[3])));
        assert.equal(matched,shape==='miss'?0n:BigInt(n));
        assert.equal(rate, BigInt(shape==='staggered'?book.at(-1)[1]:0));
        row[method] = used(await tx(bench[method].send(book,gas)));
      }
      rows[n]=row;
    }
    byShape[shape]=rows;
  }
  return byShape;
}

async function cost(ctx,n,mode='normal') {
  console.log('Market receipts: seats',n,mode);
  const c = await ctx.fresh({step:86400,rounds:3,fee:127,shortBps:2500,eventMax:30000},33);
  const {users,market:m,source,mark,advance,asset} = c;
  const result = {};
  let i=0;
  for(const [bid,limit,,q] of staggered(n)) {
    const r = await tx(m.connect(users[++i]).place(bid,limit,q,1000000));
    if(i===1) result.firstPlace=used(r);
    result.lastPlace=used(r);
  }
  if(n===32) await expectFail(()=>m.connect(users[33]).place.staticCall(true,1,2,1000000));
  result.publish=used(await mark(1,100000));
  result.open=used(await advance(1));
  assert.equal(await m.matched(),BigInt(n));
  result.renewMark=used(await mark(2,101000));
  result.renew=used(await advance(2));
  assert.equal(await m.matched(),BigInt(n));
  let stopGas = 0;
  for(const user of users.slice(1,n+1)) stopGas += used(await tx(m.connect(user).stop()));
  result.stopAll=stopGas;
  const relayBefore = await m.cash(c.relay.address);
  if (mode==='priceTimeout') {
    await c.mine(c.time(3)+c.cfg.step/2-1);
    await expectFail(()=>m.advance.staticCall(3));
    await c.at(c.time(3)+c.cfg.step/2);
  } else result.closeMark=used(await mark(3,72000));
  result.closeAndDetach=used(await advance(3));
  assert.equal(await m.price(),mode==='priceTimeout'?101000n:72000n);
  assert.equal(await m.cash(c.relay.address)-relayBefore,mode==='priceTimeout'?0n:127n);
  assert.equal(await m.next(),0n);
  assert.equal(await m.count(),0n);
  assert.equal(await m.escrow(),BigInt(n)*30000n);
  if(n) {
    if (mode==='reportTimeout') {
      const due = c.time(3)+2*c.cfg.step;
      await c.mine(due-1);
      await expectFail(()=>m.resolve.staticCall());
      await c.at(due);
    } else result.report=used(await tx(m.connect(source).report(15000,proof)));
    // These runs deliberately give the fallback and timely report equal value.
    // Check provenance as well as amount; check.mjs varies both separately.
    assert.equal(await m.proof(),mode==='reportTimeout'?'0x'+'00'.repeat(32):proof);
    result.resolve=used(await tx(m.resolve()));
    assert.equal(await m.eventPaid(),15000n);
    await expectFail(()=>m.resolve.staticCall());
    let claimGas=0;
    for(const user of users.slice(1,n+1).reverse()) {
      claimGas+=used(await tx(m.connect(user).collectEvent()));
      claimGas+=used(await tx(m.connect(user).withdraw()));
    }
    result.collectAndWithdrawAll=claimGas;
  }
  assert.equal(await m.escrow(),0n);
  for(const [name,u] of [['sponsorPull',users[0]],['relayPull',c.relay]]) {
    if(await m.cash(u.address)) result[name]=used(await tx(m.connect(u).withdraw()));
  }
  assert.equal(await asset.balanceOf(m.target),0n);
  return result;
}

// Compare a persistent rank index with a direct sum of realized transfers. It
// deliberately has no custody or matching code and never controls the market.
async function indexCost(ctx) {
  const costs = {};
  for (const n of [32,1024,1048576]) {
    const idx = await ctx.deploy('PrefixBench',n);
    const history = [];
    const rows = {};
    const high = (1n<<64n)-1n;
    for (const [key,k,d] of [['cold',1,25n],['rewrite',1,-8n],['full',n,-10n],
        ['partial',n/2+1,9n],['idle',0,0n],['wide',n-1,high],['reverse',n-1,-high]]) {
      const receipt = await tx(idx.record(k,d));
      rows[key] = used(receipt);
      history.push([k,d]);
      for(const [a,b] of [[0,n],[0,1],[1,n-1],[n/2,n],[n-1,n],[2,2]]) {
        const expected = history.reduce((s,[q,p])=>s+p*BigInt(Math.max(0,Math.min(q,b)-a)),0n);
        assert.equal(await idx.value(a,b),expected);
      }
    }
    rows.read = used(await tx(idx.value.send(1,n-1)));
    await expectFail(()=>idx.record.staticCall(n+1,1));
    costs[n]=rows;
  }
  return costs;
}

async function main(ctx) {
  const bench = await ctx.deploy('AuctionBench');
  await testLedger(ctx); await testBoundaries(ctx); await testAuctions(bench);
  await testVault(await ctx.fresh()); console.log('Six-mark vault/market lifecycle: passed');
  await testPair(ctx); await testFlowClock(ctx);
  const {process:queues,enqueue,claim} = await fullQueues(ctx);
  const holders = {1:await holderScale(ctx,0),1024:await holderScale(ctx,1023)};
  console.log('Queue and pooled-holder checks:',queues,holders);
  assert.equal(holders[1],holders[1024]);
  const market = {32:await cost(ctx,32)};
  assert(market[32].closeAndDetach < 4000000);
  assert(market[32].renew < 2000000);
  assert(queues < 3000000);
  if(process.argv.includes('--gas')) for(const n of [0,2,8,16]) market[n]=await cost(ctx,n);
  const auctions = process.argv.includes('--gas') ? await priceBooks(bench) : undefined;
  const prefix = await indexCost(ctx);
  const failures = {};
  if(process.argv.includes('--gas')) {
    for (const mode of ['priceTimeout','reportTimeout']) failures[mode]=await cost(ctx,32,mode);
  }
  const results = {market,holders,queues,auctions,prefix,flows:{enqueue,claim},failures};
  console.log('GAS',JSON.stringify(results));
  if (process.argv.includes('--verify')) {
    assert.deepEqual(results,JSON.parse(read('examples/gas.json')),'receipt fixture mismatch');
    for (const [path,r] of Object.entries({normal:market[32],...failures})) {
      const total = r.stopAll + (r.closeMark ?? 0) + r.closeAndDetach + (r.report ?? 0)
        + r.resolve + r.collectAndWithdrawAll + r.sponsorPull + r.relayPull;
      console.log(`32-seat close (${path}): ${total} gas`);
    }
    console.log(`Vault queue (enqueue, process, claim): ${enqueue+queues+claim} gas`);
    console.log('All receipt measurements match');
  }
  console.log('All local EVM checks passed');
}
try { await runLocal(compile(),main); }
catch(e) {console.error(e.shortMessage??e.message, e.stack.split('\n').slice(1).join('\n'));process.exitCode=1;}
