/* Offline searchLabels check. Point CE_SOURCE at the pinned CE files and GRAPHQL_MODULE at
 * the graphql directory in a private install of graphql@16.11.0 @apollo/client@3.5.10
 * graphql-tag@2.12.6 traverse@0.6.8 jiti@2.7.0. Run node --test graphql_persist.test.cjs
 * or node graphql_persist.cjs to inspect the three documents and diagnostics.
 */
const assert = require('node:assert/strict');
const { createHash } = require('node:crypto');
const { readFileSync } = require('node:fs');
const { createRequire } = require('node:module');
const { resolve } = require('node:path');

const ce = '1d622aeef067af01274e9569ac3760c8c15c7e1d';
const frontend = 'app/assets/javascripts/';
const labels = frontend + 'work_items/list/graphql/';
const packages = createRequire(resolve(process.env.GRAPHQL_MODULE, 'package.json'));
const gql = require(process.env.GRAPHQL_MODULE);
const { ApolloClient, HttpLink, InMemoryCache, gql: tag } = packages('@apollo/client/core');

function source(path, sha256) {
  const bytes = readFileSync(resolve(process.env.CE_SOURCE, path));
  assert.equal(createHash('sha256').update(bytes).digest('hex'), sha256, path);
  return bytes.toString('utf8');
}

function persistence() {
  const path = frontend + 'lib/apollo/persist_link.js';
  const link = source(path, '8e261ef19758d2a136dcdc64b84fd654eca3d0c0bc3d355089e0f6d3354788d3');
  // Load only the verified CE module, resolving its imports from the isolated install.
  const alias = Object.fromEntries(['graphql', '@apollo/client/core', 'traverse']
    .map((name) => [name, packages.resolve(name)]));
  const loader = packages('jiti').createJiti(__filename, { alias, fsCache: false });
  return loader.evalModule(link, { filename: resolve(process.env.CE_SOURCE, path) });
}

async function capture(query, isProject, persistLink) {
  const posts = [];
  const http = new HttpLink({
    uri: '/api/graphql',
    async fetch(uri, options) {
      assert.equal(uri, '/api/graphql');
      assert.equal(options.method, 'POST');
      posts.push(JSON.parse(options.body));
      return Response.json({ data: { [isProject ? 'project' : 'group']: null } });
    },
  });
  const client = new ApolloClient({ cache: new InMemoryCache(), link: persistLink.concat(http) });
  try {
    await client.query({ query, variables: { fullPath: 'fixture', isProject } });
    assert.equal(posts.length, 1);
    return posts[0];
  } finally {
    client.stop();
  }
}

async function compare() {
  assert.equal(gql.version, '16.11.0');
  assert.equal(packages('@apollo/client/package.json').version, '3.5.10');
  assert.equal(packages('graphql-tag/package.json').version, '2.12.6');
  assert.equal(packages('traverse/package.json').version, '0.6.8');
  const schema = gql.buildClientSchema(JSON.parse(source('public/-/graphql/introspection_result.json',
    '1f17039d94992b390ad34a53d6b5a4e331fae8a0d25d9cc68edd812cb7fc84d9')).data);
  const query = source(labels + 'search_labels.query.graphql',
    '9abdaefc8c7a0d57be6028ec39c03201669d6fdfdd6732f079b739025a558541');
  const fragment = source(labels + 'label.fragment.graphql',
    '0341bc2a7f42f411468be79b82ca10e69e596616f6799dcf7749540c0e9f5392');
  const errors = (doc) => gql.validate(schema, doc).map(({ message, locations }) => ({ message, locations }));
  const text = query + '\n' + fragment;
  const document = gql.parse(text);
  const raw = { query: text, errors: errors(document) };
  const stripped = gql.visit(document, {
    Directive(node) { if (node.name.value === 'persist') return null; },
    Field(node) { if (node.name.value === '__persist') return null; },
  });
  const control = { query: gql.print(stripped), errors: errors(stripped) };
  const operation = tag(text);
  assert.equal(gql.print(operation), gql.print(document));
  const { getPersistLink } = persistence();
  const client = [];
  for (const isProject of [false, true]) {
    const body = await capture(operation, isProject, getPersistLink());
    client.push({ ...body, errors: errors(gql.parse(body.query)) });
  }
  return { ce_sha: ce, requests_executed: 0, behavioral_passes: 0, raw, control, client };
}

module.exports = { compare };
if (require.main === module) {
  compare().then((report) => console.log(JSON.stringify(report, null, 2)));
}
