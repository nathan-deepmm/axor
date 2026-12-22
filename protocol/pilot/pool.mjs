import {Contract, MaxUint256} from 'ethers';
import assert from 'node:assert/strict';
import {tx,expectFail,proof,read,gas} from './local.mjs';
import {vaultOracle} from './check.mjs';

async function open(ctx,amount,cap,side=true) {
  const {asset,market,users,deploy,tick} = ctx;
  const alice = users[1];
  const v = (await deploy('RollingVault',market.target,side,0,cap)).connect(alice);
  await tx(asset.connect(alice).approve(v.target,MaxUint256));
  await tx(v.requestDeposit(1,amount,amount,alice.address));
  await tick(1,100);
  await tx(v.process()); await tx(v.claim(1)); await tx(v.post());
  return v;
}

// Use the published v2-core artifact, not an exchange interface double. The
// separate transfers and pair calls here are for an isolated chain, not a router.
export async function testPair({fresh}) {
  const c = await fresh({rounds:3,eventMax:5});
  const {users,asset,market:m,source,deploy,tick,mark,advance} = c;
  const [,alice,short,trader] = users;
  const v = await open(c,1000000,10000);
  await tx(m.connect(short).place(false,0,10000,1050000));
  await tick(2,100);
  const artifact = name => JSON.parse(read(`node_modules/@uniswap/v2-core/build/UniswapV2${name}.json`));
  const factory = await deploy(artifact('Factory'),users[0].address);
  await tx(factory.createPair(v.target,asset.target));
  const pair = new Contract(await factory.getPair(v.target,asset.target),artifact('Pair').abi,alice);
  const vFirst = await pair.token0() === v.target;
  await tx(v.transfer(pair.target,400000)); await tx(asset.connect(alice).transfer(pair.target,400000));
  await tx(pair.mint(alice.address)); assert((await pair.balanceOf(alice.address))>0n);
  async function swap(input,output,dx) {
    const [r0,r1] = await pair.getReserves();
    const zeroIn = (input===v)===vFirst;
    const [x,y] = zeroIn ? [r0,r1] : [r1,r0];
    const dy = dx*997n*y / (x*1000n + dx*997n);
    const old = await output.balanceOf(trader.address);
    await tx(input.connect(trader).transfer(pair.target,dx));
    await tx(pair.connect(trader).swap(zeroIn?0:dy,zeroIn?dy:0,trader.address,'0x'));
    assert.equal(await output.balanceOf(trader.address),old+dy);
    const [s0,s1] = await pair.getReserves(); assert(s0*s1>=r0*r1);
    return dy;
  }
  await mark(3,95);
  const bought = await swap(asset,v,10000n);
  assert.equal(await m.quantity(v.target),10000n); assert.equal(await m.next(),3n);
  assert.equal(await v.totalSupply(),1000000n); assert.equal(await v.backing(),1000000n);
  await advance(3);
  assert(await m.pendingRights(v.target)); assert.equal(await m.escrow(),50000n);
  const sold = await swap(v,asset,bought/2n); assert(sold>0n);
  await expectFail(()=>v.redeemFinal.staticCall(1,0,alice.address));
  await tx(m.connect(source).report(3,proof)); await tx(m.resolve());
  await tx(m.connect(short).collectEvent());
  const lp = await pair.balanceOf(alice.address);
  await tx(pair.transfer(pair.target,lp)); await tx(pair.burn(alice.address));
  const remaining = await v.balanceOf(trader.address);
  const expected = remaining*980000n/1000000n;
  assert.deepEqual([bought,sold,remaining,expected],[9727n,5030n,4864n,4766n]);
  const cash = await asset.balanceOf(trader.address);
  await tx(v.connect(trader).redeemFinal(remaining,expected,trader.address));
  assert.equal(await asset.balanceOf(trader.address),cash+expected);
  assert.equal(await v.backing(),980000n-expected); assert.equal(await m.escrow(),0n);
  console.log('Uniswap V2 core: LP mint, two-way swap across cutoff, LP burn, retained coupon and redemption passed');
}

export async function testFlowClock({fresh,deploy,asset,source,now,users}) {
  const unready = await deploy('LocalMarket',asset.target,source.address,await now()+2000,400,3,1,10000,0);
  assert.equal(await unready.funded(),false);
  await expectFail(()=>deploy('RollingVault',unready.target,true,0,1));
  await tx(asset.connect(users[0]).approve(unready.target,3));
  await tx(unready.fund());
  const ready = await deploy('RollingVault',unready.target,true,0,1);
  assert.equal(await ready.market(),unready.target);
  const c = await fresh({rounds:5});
  const {market:m,tick} = c;
  const a=users[1], b=users[2];
  const v = await open(c,100,1);
  await expectFail(()=>v.requestRedeem.staticCall(2,1,0,a.address));
  await tick(2,100); await tick(3,100);
  await tx(v.requestDeposit(4,1,0,a.address));
  assert(!await m.active(v.target)); // immediate release of unmatched seat
  await expectFail(()=>v.process.staticCall()); await tx(v.cancel(2));
  await expectFail(()=>v.post.staticCall());
  await tx(v.requestDeposit(4,20,0,b.address));
  await tick(4,100); await tick(5,100);
  await expectFail(()=>v.refundEndedDeposits.staticCall());
  await tx(v.process()); await tx(v.claim(3)); assert.equal(await v.balanceOf(b.address),20n);
  await tx(v.claim(2)); assert.equal(await v.backing(),120n);

  // Independently withdraw a terminal deposit while earlier escrow is disputed.
  const e = await fresh({rounds:3,eventMax:4});
  const w = await open(e,100,1,false);
  await tx(e.market.connect(b).place(true,0,1,120));
  await e.tick(2,96);
  await tx(w.requestRedeem(3,100,0,a.address)); await tx(w.requestDeposit(3,7,0,b.address));
  await e.tick(3,100);
  await tx(w.refundEndedDeposits()); await tx(w.claim(3));
  await expectFail(()=>w.process.staticCall());
  await tx(e.market.connect(e.source).report(1,proof)); await tx(e.market.resolve());
  await tx(w.process()); assert.equal((await w.requests(2)).output,95n); await tx(w.claim(2));
  assert.equal(await w.totalSupply(),0n);

  // Failure with shares outstanding cannot silently recapitalize old holders.
  const z = await fresh({rounds:4});
  const x = await open(z,100,1);
  await tx(z.market.connect(b).place(false,0,1,100)); await z.tick(2,100);
  await z.tick(3,0); await tx(x.redeemFinal(100,0,a.address));
  assert(await x.failed()); assert.equal(await x.totalSupply(),0n);
  const y = await fresh({rounds:3,fee:1});
  const f = await open(y,100,1);
  await y.tick(2,20); assert.equal(await f.backing(),99n); assert.equal(await y.market.matched(),0n);
  assert.equal(await f.totalSupply(),100n); // an unfilled, checked order costs its share
  console.log('Late processing, cancellation, escrow, exhausted capital and unfilled fee checks passed');
}

export async function fullQueues({fresh}) {
  const c = await fresh({rounds:5});
  const {users,market,asset,tick} = c;
  const a = users[1];
  const v = await open(c,16,1);
  await tx(market.connect(users[2]).place(false,0,1,100));
  await tick(2,16); await tick(3,16);
  const orders = Array.from({length:16},()=>[1,0]);
  let enqueue = 0, claim = 0;
  for (let i=0;i<16;i++) {
    enqueue += Number((await tx(v.requestDeposit(4,1,0,a.address))).gasUsed);
    enqueue += Number((await tx(v.requestRedeem(4,1,0,a.address))).gasUsed);
  }
  await expectFail(()=>v.requestDeposit.staticCall(4,1,0,a.address));
  await expectFail(()=>v.requestRedeem.staticCall(4,1,0,a.address));
  await tick(4,15);
  const receipt = await tx(v.process(gas));
  const oracle = vaultOracle(15,16,orders,orders);
  for (let i=0;i<16;i++) {
    const dep = await v.requests(2+i*2), out = await v.requests(3+i*2);
    assert.equal(oracle.issues[i],null); assert.equal(dep.output,1n); assert.equal(dep.state,2n);
    assert.equal(out.output,BigInt(oracle.payouts[i]));
  }
  assert.equal(await v.backing(),BigInt(oracle.assets));
  assert.equal(await v.totalSupply(),BigInt(oracle.supply));
  assert.equal(await v.reservedAssets(),await asset.balanceOf(v.target));
  for (let id=2;id<34;++id) claim += Number((await tx(v.claim(id))).gasUsed);
  assert.equal(await v.reservedAssets(),0n);
  assert.equal(await asset.balanceOf(v.target),0n);
  return {process:Number(receipt.gasUsed),enqueue,claim};
}

export async function holderScale({fresh},extra) {
  const c = await fresh({rounds:4,step:4000});
  const {market,users,tick,deploy} = c;
  const v = await open(c,1000000,10000);
  await tx(market.connect(users[2]).place(false,0,10000,2000000));
  await tick(2,100);
  const dist = (await deploy('TestHolders')).connect(users[1]);
  await tx(v.approve(dist.target,MaxUint256));
  for(let i=0;i<extra;i+=256) await tx(dist.distribute(v.target,i,Math.min(256,extra-i),gas));
  assert.equal(await v.balanceOf(users[1].address),1000000n-BigInt(extra));
  const receipt = await tick(3,102);
  assert.equal(await v.backing(),1020000n); assert.equal(await market.count(),2n);
  return Number(receipt.gasUsed);
}
