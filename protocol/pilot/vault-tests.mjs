import assert from 'node:assert/strict';

// Parent supplies a fresh C1 market: six marks, full short protection, zero fee/event.
export async function testVault(ctx) {
  const { deploy, market, users, tx, mark, advance, asset, expectFail } = ctx;
  const [, alice, bob, short, relay] = users;
  const a = alice.address, b = bob.address;
  const v = await deploy('RollingVault', await market.getAddress(), true, 500, 10);
  const addr = await v.getAddress();
  const va = v.connect(alice), vb = v.connect(bob), vr = v.connect(relay);
  const beforeA = await asset.balanceOf(a), beforeB = await asset.balanceOf(b);
  const claim = id => tx(vr.claim(id));
  const request = async promise => { await tx(promise); return v.lastId(); };
  const reconcile = async () => {
    assert.equal(await asset.balanceOf(addr),
      7n + await v.idle() + await v.pendingAssets() + await v.reservedAssets());
    assert.equal(await v.balanceOf(addr), await v.claimableShares() + await v.lockedShares());
    assert.equal(await v.totalSupply(), await v.balanceOf(a) + await v.balanceOf(b) + await v.balanceOf(addr));
    assert.equal(await v.backing(), await v.idle() + await market.cash(addr) + await market.stake(addr));
  };

  assert.equal(await v.decimals(), await asset.decimals());
  await tx(asset.connect(relay).transfer(addr, 7)); // not the first shareholder's money
  for (const user of [alice, bob]) await tx(asset.connect(user).approve(addr, 1000));
  await expectFail(() => va.requestDeposit.staticCall(2, 1, 0, a));
  const initial = await request(va.requestDeposit(1, 80, 80, a));
  const cancelled = await request(vb.requestDeposit(1, 11, 0, a));
  const delayed = await request(vb.requestDeposit(1, 20, 20, b));
  await expectFail(() => va.cancel.staticCall(cancelled));
  await tx(vb.cancel(cancelled));
  await claim(cancelled); // refund to sender, not the intended beneficiary
  assert.equal(await asset.balanceOf(b), beforeB - 20n);
  assert.equal(await v.backing(), 0n);
  assert.equal(await v.totalSupply(), 0n);
  await expectFail(() => v.process.staticCall());
  await expectFail(() => v.post.staticCall());
  await expectFail(() => v.claim.staticCall(initial));
  await reconcile();
  await mark(1, 10);
  await expectFail(() => va.cancel.staticCall(initial));
  await expectFail(() => va.requestDeposit.staticCall(1, 1, 0, a));
  await advance(1);
  await tx(vr.process());
  await expectFail(() => v.process.staticCall());
  assert.equal(await v.totalSupply(), 100n);
  assert.equal(await v.backing(), 100n);
  await claim(initial);
  await expectFail(() => v.claim.staticCall(initial));
  await expectFail(() => va.redeemFinal.staticCall(1, 0, a));
  await reconcile();

  // Admit in full before any trade; one standing seat retries after a complete miss.
  await tx(vr.post());
  await expectFail(() => v.post.staticCall());
  await mark(2, 10);
  await advance(2);
  assert.equal(await market.active(addr), true);
  assert.equal(await market.quantity(addr), 0n);
  assert.equal(await market.stake(addr), 100n);
  await tx(market.connect(short).place(false, 0, 5, 100));
  await mark(3, 10);
  await advance(3);
  assert.equal(await market.quantity(addr), 5n);
  assert.equal(await v.totalSupply(), 100n);
  await reconcile();

  // First request stops the held seat. Escrowed and uncollected shares bear the loss.
  const out = await request(va.requestRedeem(4, 20, 18, a));
  const tooHigh = await request(va.requestRedeem(4, 1, 2, b));
  const entry = await request(vb.requestDeposit(4, 18, 20, b));
  const refund = await request(vb.requestDeposit(4, 9, 11, a));
  assert.equal(await v.lockedShares(), 21n);
  assert.equal(await v.pendingAssets(), 27n);
  await expectFail(() => va.transfer.staticCall(b, 60));
  await tx(va.approve(b, 10));
  await mark(4, 8);
  await expectFail(() => va.cancel.staticCall(out));
  await expectFail(() => v.process.staticCall());
  await tx(vb.transferFrom(a, b, 10)); // ordinary ERC-20 sale between observation and relay
  assert.equal(await market.quantity(addr), 5n);
  assert.equal(await v.lockedShares(), 21n);
  await advance(4);
  assert.equal(await market.active(addr), false);
  assert.equal(await market.cash(addr), 90n); // 100 + 5*(8-10)
  await expectFail(() => v.post.staticCall());
  await expectFail(() => va.requestDeposit.staticCall(5, 1, 0, a));
  await tx(vr.process());
  assert.equal((await v.requests(out)).output, 18n);
  assert.equal((await v.requests(entry)).output, 20n);
  assert.equal(await v.reservedAssets(), 27n);
  assert.equal(await v.claimableShares(), 41n);
  assert.equal(await v.backing(), 90n);
  assert.equal(await v.totalSupply(), 100n);
  await reconcile();

  // Only the post-flow 90 can trade; old payouts remain callable independently.
  await tx(vr.post());
  assert.equal(await market.stake(addr), 90n);
  for (const id of [out, tooHigh, refund, delayed, entry]) await claim(id);
  assert.equal(await v.balanceOf(a), 50n);
  assert.equal(await v.balanceOf(b), 50n);
  await expectFail(() => v.claim.staticCall(out));
  await reconcile();
  await mark(5, 9);
  await advance(5);
  assert.equal(await market.quantity(addr), 5n);

  // Maturity: refund unopened money, price prior exits first, then pull to zero.
  const finalOut = await request(va.requestRedeem(6, 10, 10, b));
  const expired = await request(va.requestDeposit(6, 13, 0, b));
  await expectFail(() => v.refundEndedDeposits.staticCall());
  await mark(6, 11);
  await advance(6);
  assert.equal(await market.next(), 0n);
  await tx(vr.refundEndedDeposits());
  await claim(expired);
  await expectFail(() => vb.redeemFinal.staticCall(50, 0, b));
  await tx(vr.process());
  assert.equal(await v.reservedAssets(), 10n);
  assert.equal(await v.backing(), 90n); // 90 + 5*(11-9) - 10
  await expectFail(() => v.post.staticCall());
  await expectFail(() => va.redeemFinal.staticCall(40, 41, a));
  await tx(va.redeemFinal(40, 40, a));
  await tx(vb.redeemFinal(50, 50, b));
  await claim(finalOut);
  assert.equal(await v.totalSupply(), 0n);
  assert.equal(await v.backing(), 0n);
  assert.equal(await v.reservedAssets(), 0n);
  assert.equal(await asset.balanceOf(a), beforeA - 22n);
  assert.equal(await asset.balanceOf(b), beforeB + 22n);
  await reconcile();
}
