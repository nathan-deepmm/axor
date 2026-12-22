import {execFileSync} from 'node:child_process';
import assert from 'node:assert/strict';
import {ZeroHash} from 'ethers';
import {gas,tx,proof,expectFail} from './local.mjs';

// Python numbers remain exact even above JS's safe integer range.
const json = x => JSON.stringify(x, (_,v) => typeof v === 'bigint' ? v.toString() : v);
function python(program, input) {
  return JSON.parse(execFileSync('python3',['-c',program],{input:json(input),encoding:'utf8',maxBuffer:16<<20}));
}
const common = `
import json, sys
from replay import replay
from tree import clear
from vault_model import convert, Order
from dataclasses import asdict
obj = json.load(sys.stdin)
def exact(v):
    if type(v) is int: return str(v)
    if isinstance(v, dict): return {k:exact(x) for k,x in v.items()}
    if isinstance(v, (list, tuple)): return [exact(x) for x in v]
    return v
`;
export const vaultOracle = (assets,supply,exits,deposits) => python(common + `
x = convert(obj[0],obj[1],exits=[Order(*x) for x in obj[2]],deposits=[Order(*x) for x in obj[3]])
print(json.dumps(asdict(x)))`,[assets,supply,exits,deposits]);

function reference(trace) {
  return python(common + `
for x in obj['actions']:
    if x[0] == 'place': x[6] = int(x[6])
    if x[0] == 'mark': x[3] = int(x[3])
print(json.dumps(exact(replay(obj))))`,trace);
}

const num = x => {
  const n = Number(x); assert(Number.isSafeInteger(n)); return n;
};
// Record actual transaction time. Every successful action is compared, not just final totals.
async function differential(ctx, script) {
  const {market:m,cfg,users,source,relay,asset,now,at,time} = ctx;
  const people = {sponsor:users[0], relay, backup:users[37]};
  for (let i=1;i<=8;i++) people[`p${i}`] = users[i];
  const actions = [], snapshots = [], withdrawn = {}, tracked = new Set(['sponsor','relay','backup']);
  let received = BigInt(cfg.fee) * BigInt(cfg.rounds), sent = 0n;
  async function snapshot() {
    const [next,price,rate,matched,funding,sponsor,escrow,locked,custody,count] = await Promise.all([
      m.next(),m.price(),m.rate(),m.matched(),m.funding(),m.subsidy(),m.escrow(),m.locked(),asset.balanceOf(m.target),m.count()]);
    const cash = {}, seats = {}, rights = {};
    let accounts=0n, pull=0n, long=0n, short=0n;
    await Promise.all([...tracked].map(async name => {
      const address = people[name].address;
      const [balance,b,q,[l,s],active] = await Promise.all([
        m.cash(address),m.stake(address),m.quantity(address),m.rights(address),m.active(address)]);
      if (balance) cash[name] = balance;
      if (l||s) rights[name] = [l,s];
      if (active) seats[name] = [b,q];
      else assert(!b && !q);
      accounts += b; pull += balance;
    }));
    await Promise.all(Array.from({length:num(count)},async (_,i) => {
      const s = await m.seats(i);
      if (s.isLong) long+=s.lots; else short+=s.lots;
    }));
    assert.equal(long,matched); assert.equal(short,matched);
    assert.equal(locked,accounts); assert.equal(num(count),Object.keys(seats).length);
    assert.equal(custody,accounts+pull+escrow+sponsor);
    assert.equal(custody+sent,received);
    return JSON.parse(json({next,price,rate,matched,funding,sponsor,escrow,cash,seats,rights,withdrawn}));
  }
  const act = async (op,...args) => {
    const [a,b,...rest] = args;
    if (people[a]) tracked.add(a);
    switch (op) {
      case 'place': await tx(m.connect(people[a]).place(b,...rest,gas)); received += BigInt(rest.at(-1)); break;
      case 'stop': await tx(m.connect(people[a]).stop(gas)); break;
      case 'mark': await tx(m.connect(source).mark(a,time(a),b,gas)); break;
      case 'advance': await tx(m.connect(people[b]).advance(a,gas)); break;
      case 'report': await tx(m.connect(source).report(a,proof,gas)); break;
      case 'resolve': await tx(m.resolve(gas)); break;
      case 'collect': await tx(m.connect(people[a]).collectEvent(gas)); break;
      case 'withdraw': {
        const before = await asset.balanceOf(people[a].address);
        await tx(m.connect(people[a]).withdraw(gas));
        const change = await asset.balanceOf(people[a].address) - before;
        assert(change>0n); sent += change; withdrawn[a] = (withdrawn[a]??0n) + change; break;
      }
      default: throw Error(op);
    }
    actions.push([op,await now(),...args]); snapshots.push(await snapshot());
  };
  const tick = async (k,p,who='relay') => {await at(time(k)); await act('mark',k,p); await act('advance',k,who);};
  await script({act,tick,time,at,m,ctx});
  const expected = reference({config:cfg,actions});
  for (const [i,actual] of snapshots.entries()) {
    try { assert.deepEqual(actual,expected[i]); }
    catch (error) { console.error('Mismatch after',i,actions[i]); throw error; }
  }
  return snapshots.length;
}

export async function testLedger({fresh}) {
  let checks=0;
  checks += await differential(await fresh({rounds:4,step:864000,fee:97,shortBps:2500,eventMax:30000}),
    async ({act,tick,at,time}) => {
      await act('place','p1',true,500,10,1250000);
      await act('place','p2',true,500,4,430000);
      await act('place','p3',false,-365,6,320000);
      await act('place','p4',false,365,6,500000);
      await act('place','p5',false,501,6,290000);
      await act('place','p6',true,-500,5,430000);
      await act('stop','p6'); // swap-and-pop slot reuse
      await tick(1,100000);
      await act('stop','p1'); await act('stop','p5'); await act('withdraw','p5');
      await act('place','p7',true,-300,5,730000);
      await tick(2,102000,'backup');
      await act('withdraw','p1');
      await tick(3,149000); // cap exhausted before new position
      await at(time(4)); await act('mark',4,119000); await act('report',15000);
      await act('advance',4,'relay'); await act('resolve');
      await act('collect','p4'); await act('collect','p2');
      for (const who of ['p2','p4','relay','backup','sponsor']) await act('withdraw',who);
    });
  for (const [max,amount] of [[5,null],[5,0],[5,5],[5,2]]) {
    checks += await differential(await fresh({rounds:2,fee:7,shortBps:2500,eventMax:max}),
      async ({act,tick,at,time}) => {
        await act('place','p1',true,-1,3,500);
        await act('place','p2',false,-1,3,200);
        await tick(1,100); await act('stop','p2');
        if (amount===null) {
          await at(time(2)+200); await act('advance',2,'backup');
          await at(time(2)+800);
        } else {
          await at(time(2)+99); await act('mark',2,98);
          await act('report',amount); await at(time(2)+810); await act('advance',2,'backup');
        }
        await act('resolve'); await act('collect','p2'); await act('collect','p1');
        await act('withdraw','p1'); await act('withdraw','p2');
      });
  }
  checks += await differential(await fresh({step:31536000, rounds:3}), async ({act,tick}) => {
    for (let i=1;i<=4;i++) await act('place',`p${i}`,i<3,-10000,4294967295,2n**96n-1n);
    await tick(1,2n**64n-1n); await tick(2,2n**64n-1n); await tick(3,0);
    await act('withdraw','p1');
  });
  checks += await differential(await fresh({rounds:5,fee:11}), async ({act,tick,at,time}) => {
    await tick(1,90); await act('place','p1',true,0,4,420); await act('place','p2',false,0,4,420);
    await tick(2,100); await at(time(3)+200); await act('advance',3,'backup');
    await act('withdraw','p2'); await act('withdraw','sponsor');
  });
  checks += await differential(await fresh({rounds:4,fee:9}), async ({act,tick}) => {
    await act('place','p1',true,0,1,120); await act('place','p2',false,0,1,120);
    await tick(1,100); await tick(2,0); await act('withdraw','p1'); await act('withdraw','p2');
  });
  console.log('Python/EVM state snapshots and cash conservation:',checks);
}

export async function testBoundaries({fresh}) {
  const {market:m,users,source,mark,mine,time,advance} = await fresh({rounds:2,eventMax:7,fee:3});
  const a = m.connect(users[1]), b = m.connect(users[2]), oracle = m.connect(source);
  await expectFail(()=>m.fund.staticCall());
  for (const bad of [[true,10001,1,10],[false,-10001,1,10],[true,0,0,10],[true,0,1,6]])
    await expectFail(()=>a.place.staticCall(...bad));
  await tx(a.place(true,0,1,130)); await tx(b.place(false,0,1,130));
  await expectFail(()=>a.place.staticCall(true,0,1,130));
  await expectFail(()=>oracle.mark.staticCall(1,time(1),99));
  await mine(time(1)-100);
  await expectFail(()=>a.stop.staticCall());
  await expectFail(()=>m.connect(users[3]).place.staticCall(true,0,1,130));
  await mine(time(1));
  await expectFail(()=>m.mark.staticCall(1,time(1),100));
  await expectFail(()=>oracle.mark.staticCall(1,time(1)-1,100));
  await expectFail(()=>oracle.mark.staticCall(2,time(2),100));
  await expectFail(()=>m.advance.staticCall(1));
  await mark(1,100,1);
  await expectFail(()=>oracle.mark.staticCall(1,time(1),101));
  await expectFail(()=>a.stop.staticCall());
  await advance(1);
  await expectFail(()=>m.advance.staticCall(1));
  await tx(a.stop()); await expectFail(()=>a.stop.staticCall());
  await expectFail(()=>oracle.report.staticCall(1,proof));
  await mine(time(2)+100);
  await expectFail(()=>oracle.mark.staticCall(2,time(2),100));
  await expectFail(()=>m.advance.staticCall(2));
  await mine(time(2)+200); await advance(2);
  await expectFail(()=>a.collectEvent.staticCall());
  await expectFail(()=>m.resolve.staticCall());
  await expectFail(()=>m.report.staticCall(4,proof));
  await expectFail(()=>oracle.report.staticCall(8,proof));
  await expectFail(()=>oracle.report.staticCall(4,ZeroHash));
  await mine(time(2)+800);
  await expectFail(()=>oracle.report.staticCall(4,proof));
  await tx(m.resolve()); await expectFail(()=>m.resolve.staticCall());
  await tx(a.collectEvent()); await expectFail(()=>a.collectEvent.staticCall());
  await tx(a.withdraw()); await expectFail(()=>a.withdraw.staticCall());
  await tx(b.collectEvent()); assert.equal(await m.escrow(),0n);
  await expectFail(()=>m.advance.staticCall(0));
  console.log('Order lock, source, replay, price and evidence deadlines: passed');
}

export function staggered(n) {
  return Array.from({length:n}, (_,i) => {
    const j = i>>1, bid = i%2===0;
    return [bid, bid ? 500-j : -500+j, i+1, bid ? 2 : j===0 && n>2 ? 1 : j===n/2-1 && n>2 ? 3 : 2];
  });
}
export async function testAuctions(bench) {
  let seed = 731;
  const rand = n => ((seed=(Math.imul(seed,1664525)+1013904223)>>>0) % n);
  const books = [[], ...[2,8,16,32,64,128].map(staggered)];
  for (let t=0;t<128;t++) {
    const n = rand(33), book = [];
    for (let i=0;i<n;i++) {
      const side = rand(5)<2, limit = rand(11)-5, id = i%2 ? 2n**64n-BigInt(i) : BigInt(i+1);
      book.push([side,limit,id,rand(9)===0 ? 4294967295 : rand(10)]);
    }
    for(let j=n-1;j>0;j--){const i=rand(j+1); [book[i],book[j]]=[book[j],book[i]];}
    books.push(book);
  }
  const expected = python(common + `
print(json.dumps(exact([clear([(s,p,int(i),q) for s,p,i,q in book]) for book in obj])))`,books);
  for (const [i,book] of books.entries()) {
    await Promise.all(['tree','scan','volume'].map(async method => {
      const actual = await bench[method](book);
      assert.deepEqual(JSON.parse(json(actual)),expected[i],`${method} book ${i}`);
    }));
  }
  console.log('Three Solidity matchers vs Python augmented AVL, including fills:',books.length,'books');
}
