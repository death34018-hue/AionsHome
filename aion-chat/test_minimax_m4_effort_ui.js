const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'static', 'settings.html'), 'utf8').replace(/\r\n/g, '\n');

function testMiniMaxM4EffortChoices() {
  const choices = source.slice(source.indexOf('function customModelEfforts'), source.indexOf('function newCustomModel'));
  const load = source.slice(source.indexOf('function normalizeRoutesForUi'), source.indexOf('function renderCustomRoutes'));
  const save = source.slice(source.indexOf('function collectCustomRoutes'), source.indexOf('function makeImagePresetId'));
  const context = vm.createContext({customModelRoutes: []});
  vm.runInContext(choices + load + save, context);
  for (const host of ['api.minimax.io', 'api.minimaxi.com']) {
    const base = 'https://' + host + '/v1';
    for (const effort of ['low', 'medium', 'high', 'xhigh', 'max']) {
      const model = {key: 'M4', model: 'MiniMax-M4', use_default_reasoning_effort: false, reasoning_effort: effort};
      context.customModelRoutes = context.normalizeRoutesForUi([{id: 'region', base_url: base, models: [model]}]);
      assert.equal(context.collectCustomRoutes()[0].models[0].reasoning_effort, effort);
      assert.ok(context.customEffortOptions(base, model).includes('value="' + effort + '" selected'));
    }
  }
  assert.equal(context.customModelEffort('https://api.minimax.io.example.com', 'MiniMax-M4', 'xhigh'), 'high');
  assert.equal(context.customModelEffort('https://api.minimax.io', 'other', 'medium'), 'high');
}
testMiniMaxM4EffortChoices();
