// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { getElementByField } from '../../utils/Cypress';
import { CypressFields } from '../../utils/enums/CypressFields';
import { getSessionUserId } from '../support/cart';
import { waitUntil } from '../support/polling';

interface IJaegerTag {
  key: string;
  value: unknown;
}

interface IJaegerSpan {
  operationName: string;
  processID: string;
  tags: IJaegerTag[];
}

interface IJaegerTrace {
  spans: IJaegerSpan[];
  processes: Record<string, { serviceName: string }>;
}

const parseBaggage = (header: string) =>
  Object.fromEntries(
    header.split(',').map(entry => {
      const [keyValue] = entry.split(';');
      const [key, ...value] = keyValue.split('=');
      return [decodeURIComponent(key.trim()), decodeURIComponent(value.join('=').trim())];
    })
  );

const getTag = (span: IJaegerSpan, key: string) => span.tags.find(tag => tag.key === key)?.value;

const getFrontendWebSpans = (traces: IJaegerTrace[]) =>
  traces.flatMap(trace => trace.spans.filter(span => trace.processes[span.processID]?.serviceName === 'frontend-web'));

const isProductsFetchSpan = (span: IJaegerSpan) =>
  span.operationName.includes('GET') && String(getTag(span, 'url.full') ?? '').includes('/api/products');

const findSessionTraces = (sessionId: string) =>
  cy
    .request<{ data: IJaegerTrace[] }>({
      url: '/jaeger/ui/api/traces',
      qs: {
        service: 'frontend-web',
        lookback: '10m',
        limit: 50,
        tags: JSON.stringify({ 'session.id': sessionId }),
      },
    })
    .its('body.data');

const browseShop = () => {
  const apiRequests: { url: string; baggage?: string }[] = [];
  cy.intercept('/api/**', req => {
    apiRequests.push({ url: req.url, baggage: req.headers.baggage as string | undefined });
  });

  cy.visit('/');
  getElementByField(CypressFields.ProductCard).first().click();
  getElementByField(CypressFields.ProductName).should('be.visible');
  getElementByField(CypressFields.RecommendationList).should('exist');

  return cy.wrap(apiRequests);
};

const expectBaggageCarriesEndUser = (apiRequests: { url: string; baggage?: string }[], sessionId: string) => {
  expect(apiRequests, 'captured /api requests').to.have.length.greaterThan(0);
  apiRequests.forEach(({ url, baggage }) => {
    expect(baggage, `baggage header of ${url}`).to.be.a('string');
    const entries = parseBaggage(baggage!);
    expect(entries['session.id'], `session.id baggage of ${url}`).to.eq(sessionId);
    expect(entries['enduser.id'], `enduser.id baggage of ${url}`).to.eq(sessionId);
  });
};

const waitForSessionTraces = (sessionId: string) =>
  waitUntil(
    () => findSessionTraces(sessionId),
    traces => getFrontendWebSpans(traces).some(isProductsFetchSpan),
    `frontend-web traces with a /api/products fetch span for session ${sessionId}`,
    90000,
    5000
  );

const expectSpansCarryEndUser = (traces: IJaegerTrace[]) => {
  const spans = getFrontendWebSpans(traces);
  expect(spans, 'frontend-web spans').to.have.length.greaterThan(0);
  spans.forEach(span => {
    expect(getTag(span, 'enduser.id'), `enduser.id of ${span.operationName}`).to.eq(getTag(span, 'session.id'));
  });
};

const expectFetchSpansMarkedNonSynthetic = (traces: IJaegerTrace[]) => {
  const fetchSpans = getFrontendWebSpans(traces).filter(isProductsFetchSpan);
  expect(fetchSpans, '/api/products fetch spans').to.have.length.greaterThan(0);
  fetchSpans.forEach(span => {
    expect(getTag(span, 'demo.synthetic_request'), 'demo.synthetic_request').to.eq('false');
    expect(getTag(span, 'app.synthetic_request'), 'app.synthetic_request').to.eq(undefined);
  });
};

describe('Browser telemetry', () => {
  it('browse the shop and have browser telemetry carry the end-user id', () => {
    cy.log('step 1: browse the home page and a product');
    browseShop().then(apiRequests => {
      getSessionUserId().then(sessionId => {
        cy.log('step 2: every /api request carries session.id and enduser.id baggage');
        expectBaggageCarriesEndUser(apiRequests, sessionId);

        cy.log('step 3: wait for the session traces in Jaeger');
        waitForSessionTraces(sessionId).then(traces => {
          cy.log('step 4: every frontend-web span has enduser.id equal to session.id');
          expectSpansCarryEndUser(traces);

          cy.log('step 5: fetch spans are marked as non synthetic with the demo attribute');
          expectFetchSpansMarkedNonSynthetic(traces);
        });
      });
    });
  });

  it('sends session.id and enduser.id baggage on every API request', () => {
    browseShop().then(apiRequests => {
      getSessionUserId().then(sessionId => expectBaggageCarriesEndUser(apiRequests, sessionId));
    });
  });

  it('records enduser.id on every frontend-web span and demo.synthetic_request on fetch spans', () => {
    browseShop();
    getSessionUserId().then(sessionId => {
      waitForSessionTraces(sessionId).then(traces => {
        expectSpansCarryEndUser(traces);
        expectFetchSpansMarkedNonSynthetic(traces);
      });
    });
  });
});

export {};
