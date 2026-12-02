#!/usr/bin/env node
/*
 * MAZA coin-spec contract test.
 *
 * Runs with plain node (no browser, no network). It reads the real
 * rooty.js, extracts the MAZA stateService block, and proves:
 *
 *   1. the spec is wired into the wallet's operational coin list;
 *   2. every field the send/state paths require is present and sane;
 *   3. the pinned test addresses are the ones the bundled BIP39/BIP32 stack
 *      actually derives for m/44'/13' — the vector is measured, not copied.
 *
 * Usage: node tests/test_maza_coin_spec.js
 */

const fs = require('fs');
const path = require('path');
const vm = require('vm');

const root = path.resolve(__dirname, '..');
const rootyPath = path.join(root, 'cc', 'rooty.js');
const src = fs.readFileSync(rootyPath, 'utf8');

let failures = 0;
function check(name, condition, detail) {
  if (condition) {
    console.log('PASS ' + name);
  } else {
    failures++;
    console.log('FAIL ' + name + (detail ? ' :: ' + detail : ''));
  }
}

// ---------------------------------------------------------------- wiring
check('walletCoinTargets includes maza',
  /const walletCoinTargets=Object\.freeze\(\[[^\]]*"maza"[^\]]*\]\)/.test(src));
check('walletFiatDefaults has maza',
  /maza:Object\.freeze\(\[[^\]]*\]\)/.test(src));
check('endorsed list includes maza',
  /endorsed="[^"]*maza[^"]*"/.test(src));

// ---------------------------------------------------------------- spec
const start = src.indexOf('supportedCoins["maza"].stateService={');
check('maza stateService block exists', start >= 0);
const end = src.indexOf('supportedCoins["maza"].balance=', start);
check('maza stateService block is terminated', end > start);

const assignment = 'supportedCoins["maza"].stateService=';
const objectText = src.slice(start + assignment.length, end).trim();
const spec = vm.runInNewContext('(' + objectText + ')', {});

const required = [
  'url', 'responseCoin', 'uriScheme', 'unitsPerCoin', 'decimals',
  'changeIndex', 'receiveIndex', 'initialReceiveCount', 'maximumReceiveIndex',
  'receiveBatchSize', 'focusDuration', 'focusInterval', 'requestTimeout',
  'spendableAge', 'feeTierInputs', 'minimumFeeSats', 'maximumRawTransactionHex',
  'broadcastTimeout', 'maximumZeroConfirmationObservers', 'historyTimeout',
  'broadcastStatusInterval', 'testMnemonic', 'testAddresses', 'testPassphrase',
  'testPassphraseAddress'
];
for (const field of required) {
  check('spec field ' + field, Object.prototype.hasOwnProperty.call(spec, field));
}

check('responseCoin is MAZA', spec.responseCoin === 'MAZA');
check('uriScheme is maza:', spec.uriScheme === 'maza:');
check('8 decimals', spec.decimals === 8 && spec.unitsPerCoin === 100000000);
check('fee tier is a positive integer', Number.isSafeInteger(spec.minimumFeeSats) && spec.minimumFeeSats >= 1);
check('fee tier covers a ~1kB group of inputs', spec.feeTierInputs === 6);
check('change address index 0', spec.changeIndex === 0);
check('receive range starts at 1', spec.receiveIndex === 1);
check('receive window bounded at 50', spec.maximumReceiveIndex === 50);

// ---------------------------------------------------------------- vectors
const bitcoin = require(path.join(root, 'cc', 'js', 'bitcoinjs-lib-3.3.2-POS-DEM.js'));
const ctx = { console };
ctx.window = ctx;
ctx.globalThis = ctx;
vm.createContext(ctx);
for (const file of ['js/sjcl-bip39.js', 'js/wordlist_english.js', 'js/jsbip39.js']) {
  vm.runInContext(fs.readFileSync(path.join(root, 'cc', file), 'utf8'), ctx, { filename: file });
}
const Mnemonic = new ctx.Mnemonic('english');
const network = bitcoin.networks.maza;
check('bundle network is maza/50/9/224/13',
  network && network.pubKeyHash === 50 && network.scriptHash === 9 &&
  network.wif === 224 && network.HD === 13,
  JSON.stringify(network));

const seed = Mnemonic.toSeed(spec.testMnemonic, '');
const account = bitcoin.HDNode.fromSeedHex(seed, network).derivePath("m/44'/13'/0'/0");
for (const index of [0, 1, 10]) {
  const derived = account.derive(index).getAddress().toString();
  check('testAddresses[' + index + '] is the derived address',
    derived === spec.testAddresses[index], derived + ' != ' + spec.testAddresses[index]);
}
const passSeed = Mnemonic.toSeed(spec.testMnemonic, spec.testPassphrase);
const passAccount = bitcoin.HDNode.fromSeedHex(passSeed, network).derivePath("m/44'/13'/0'/0");
check('testPassphraseAddress is the derived address',
  passAccount.derive(0).getAddress().toString() === spec.testPassphraseAddress);

// ---------------------------------------------------------------- proxy
const proxy = fs.readFileSync(path.join(root, 'cc', 'proxy.php'), 'utf8');
check('proxy.php declares MAZA p2pkhVersion 50',
  /'MAZA'=>\['p2pkhVersion'=>50,/.test(proxy));
check('proxy.php declares a 64-hex anchor hash for MAZA',
  /'MAZA'=>\[[^\]]*'anchorHash'=>'[0-9a-f]{64}'/.test(proxy));

console.log(failures === 0 ? '\nALL MAZA COIN-SPEC CHECKS PASSED' : '\n' + failures + ' CHECK(S) FAILED');
process.exit(failures === 0 ? 0 : 1);
