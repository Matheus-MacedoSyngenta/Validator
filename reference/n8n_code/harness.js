// Simulates the n8n Code-node globals so node files can be tested locally.
const fs = require('fs');
function run(file, inputItems, nodeOutputs = {}) {
  const code = fs.readFileSync(file, 'utf8');
  const $input = { first: () => inputItems[0], all: () => inputItems };
  const $ = (name) => ({ first: () => nodeOutputs[name][0], all: () => nodeOutputs[name] });
  const fn = new Function('$input', '$', code);
  return fn($input, $);
}
module.exports = { run };
