const assert = require('node:assert/strict');
const { test } = require('node:test');
const { compare } = require('./graphql_persist.cjs');

const report = compare();

test('searchLabels retains both raw directive errors and all four field errors', async () => {
  const { raw, control } = await report;
  const directive = 'Unknown directive "@persist".';
  const connection = 'Cannot query field "__persist" on type "LabelConnection".';
  const label = 'Cannot query field "__persist" on type "Label".';
  assert.deepEqual(raw.errors.map(({ locations, message }) => [locations[0].line, message]), [
    [10, directive], [18, connection], [20, label],
    [25, directive], [28, connection], [30, label],
  ]);
  assert.notEqual(raw.query, control.query);
  assert.deepEqual(control.errors, []);
});

test('the GitLab persistence link preserves the control selections on both paths', async () => {
  const { raw, control, client } = await report;
  const gql = require(process.env.GRAPHQL_MODULE);
  assert.deepEqual(client.map(({ variables }) => variables.isProject), [false, true]);
  for (const body of client) {
    assert.equal(body.operationName, 'searchLabels');
    assert.deepEqual(body.variables.searchIn, ['TITLE', 'DESCRIPTION']);
    assert.deepEqual(body.errors, []);
    assert.notEqual(body.query, raw.query);
    const types = [];
    const selections = gql.visit(gql.parse(body.query), {
      Field(node, key, parent, path, ancestors) {
        if (node.name.value === '__typename') {
          types.push(ancestors.at(-2).name.value);
          return null;
        }
      },
    });
    assert.deepEqual(types, ['group', 'project', 'Label']);
    assert.equal(gql.print(selections), control.query);
  }
});
