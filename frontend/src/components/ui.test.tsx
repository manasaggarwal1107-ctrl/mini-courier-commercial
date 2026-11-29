// Component tests: render to static markup and check the accessibility contract.
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { renderToStaticMarkup } from 'react-dom/server';
import { Badge, Breadcrumbs, Button, DataTable, Empty, Field, Modal, Notice, Skeleton, Tabs, Tooltip } from './ui';
import { ErrorState, Pagination, SelectInput, TextInput } from './ops';

const html = (el: React.ReactElement) => renderToStaticMarkup(el);

test('buttons default to type=button and expose busy state as disabled', () => {
  assert.match(html(<Button>Save</Button>), /<button type="button"/);
  assert.match(html(<Button busy>Save</Button>), /disabled=""/);
  assert.match(html(<Button variant="primary">Go</Button>), /btn-primary/);
});

test('form fields associate labels, errors and invalid state', () => {
  const out = html(<TextInput label="Email" error="Required" />);
  const id = /<label for="([^"]+)"/.exec(out)?.[1];
  assert.ok(id);
  assert.match(out, new RegExp(`<input id="${id}"[^>]*aria-invalid="true"`));
  assert.match(out, /role="alert">Required/);
  const select = html(<SelectInput label="Reason" options={['refused', { value: 'x', label: 'Other' }]} />);
  assert.match(select, /<option value="refused">Refused<\/option>/);
  assert.match(html(<Field label="Hint" hint="Help">{(id) => <input id={id} />}</Field>), /Help/);
});

test('modal is a labelled, modal dialog with a named close button', () => {
  const out = html(<Modal title="Deliver" onClose={() => undefined} description="Confirm receipt"><p>Body</p></Modal>);
  assert.match(out, /role="dialog"/);
  assert.match(out, /aria-modal="true"/);
  const labelled = /aria-labelledby="([^"]+)"/.exec(out)?.[1];
  assert.ok(labelled && out.includes(`id="${labelled}"`));
  assert.match(out, /aria-describedby=/);
  assert.match(out, /aria-label="Close dialog"/);
});

test('tabs implement roving tabindex and selection state', () => {
  const out = html(<Tabs label="Views" idBase="t" value="b" onChange={() => undefined} tabs={[{ id: 'a', label: 'A' }, { id: 'b', label: 'B' }]} />);
  assert.match(out, /role="tablist" aria-label="Views"/);
  assert.match(out, /id="t-tab-a"[^>]*aria-selected="false"[^>]*tabindex="-1"/);
  assert.match(out, /id="t-tab-b"[^>]*aria-selected="true"[^>]*tabindex="0"/);
  assert.match(out, /aria-controls="t-panel-b"/);
});

test('data tables have captions, scoped headers and a focusable scroll region', () => {
  const out = html(<DataTable caption="Runs" rows={[{ id: '1', n: 3 }]} rowKey={(r) => r.id}
    columns={[{ key: 'id', header: 'Id', render: (r) => r.id }, { key: 'n', header: 'Count', numeric: true, render: (r) => r.n }]} />);
  assert.match(out, /role="region" aria-label="Runs" tabindex="0"/);
  assert.match(out, /<caption>Runs<\/caption>/);
  assert.match(out, /<th scope="col" class="num">Count<\/th>/);
  assert.match(html(<DataTable caption="Empty" rows={[]} rowKey={() => ''} columns={[]} empty={<Empty icon="info" title="None" />} />), /None/);
});

test('status, loading and error states are announced', () => {
  assert.match(html(<Notice tone="bad" title="Failed" />), /role="alert"/);
  assert.match(html(<Notice tone="info" title="FYI" />), /role="status"/);
  assert.match(html(<Skeleton label="Loading runs" />), /role="status" aria-label="Loading runs"/);
  assert.match(html(<ErrorState message="Boom" onRetry={() => undefined} />), /Try again/);
  assert.match(html(<Badge tone="warn">late</Badge>), /badge-warn/);
});

test('pagination and breadcrumbs are navigable landmarks', () => {
  const p = html(<Pagination total={120} limit={25} offset={25} onChange={() => undefined} />);
  assert.match(p, /<nav[^>]*aria-label="Pagination"/);
  assert.match(p, /26-50 of 120/);
  const b = html(<Breadcrumbs items={[{ label: 'Operations', href: '#/live' }, { label: 'Run 7' }]} />);
  assert.match(b, /aria-label="Breadcrumb"/);
  assert.match(b, /aria-current="page">Run 7/);
});

test('tooltips are exposed to assistive technology', () => {
  const out = html(<Tooltip text="Refresh data"><button aria-label="Refresh">R</button></Tooltip>);
  assert.match(out, /role="tooltip"/);
  assert.match(out, /aria-describedby=/);
});
