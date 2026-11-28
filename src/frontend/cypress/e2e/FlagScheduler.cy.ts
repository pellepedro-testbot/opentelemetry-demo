// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { IFlag, readFlags, resolveBoolean, setFlag, waitForDefaultVariant } from '../support/flags';
import { waitUntil } from '../support/polling';

const SCHEDULER_PATH = '/feature/scheduler';
const CART_FAILURE_VARIANTS = ['10%', '100%', '25%', '50%', '75%', '90%'];
const PRESETS = ['Presentation (60s / 10-20s)', 'Frequent (15m / 1-3m)', 'Hourly (1h / 5-15m)'];
// a whole number, optionally surrounded by whitespace
const COUNTER = /^\s*\d+\s*$/;
// "adFailure = on" followed by when it started and how long it was held, e.g. "adFailure = on 10:42:07 UTC for 14s"
const AD_FAILURE_ACTIVATION = /adFailure = on\s+\d{2}:\d{2}:\d{2} UTC for \d+s/;
// the scheduler status line, whichever state it is in
const SCHEDULER_STATUS = /Scheduler (running|stopped)/;

const waitForLiveView = () => {
  cy.contains(SCHEDULER_STATUS).should('be.visible');
  cy.window().should(win => {
    const { liveSocket } = win as unknown as { liveSocket?: { main?: { isConnected(): boolean } } };
    expect(liveSocket?.main?.isConnected(), 'LiveView connected').to.eq(true);
  });
};

const visitScheduler = () => {
  cy.visit(SCHEDULER_PATH);
  waitForLiveView();
};

const getField = (label: string) => cy.contains('label', label).find('input');

const setField = (label: string, value: string) => getField(label).clear().type(value);

const getVariantCheckboxes = (flagName: string) => cy.get(`[name="variants[${flagName}][]"]`);

const getToggleAll = (flagName: string) => cy.contains(`button[phx-value-flag="${flagName}"]`, 'toggle all');

const clickButton = (label: string) => cy.contains('button', label).click();

const submitBypassingBrowserValidation = () =>
  cy.get('#scheduler-form').then($form => {
    $form[0].dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  });

const expectStatus = (status: 'Scheduler running' | 'Scheduler stopped') => {
  cy.contains(status).should('be.visible');
  cy.contains(status === 'Scheduler running' ? 'Scheduler stopped' : 'Scheduler running').should('not.exist');
};

const expectStopped = () => {
  expectStatus('Scheduler stopped');
  cy.contains('Idle').should('be.visible');
  cy.contains('button', 'Start').should('be.visible');
};

const expectError = (message: string) => cy.contains(message).should('be.visible');

const expectFollows = (first: JQuery<HTMLElement>, second: JQuery<HTMLElement>) =>
  expect(first[0].compareDocumentPosition(second[0]) & Node.DOCUMENT_POSITION_FOLLOWING).to.be.greaterThan(0);

const expectNavigation = () => {
  cy.contains('a', 'Basic').should('have.attr', 'data-phx-link', 'redirect');
  cy.contains('a', 'Advanced').should('have.attr', 'data-phx-link', 'redirect');
  cy.contains('a', 'Scheduler').should('have.attr', 'href', SCHEDULER_PATH);
  cy.contains('a', 'Basic').then($basic => {
    cy.contains('a', 'Advanced').then($advanced => {
      cy.contains('a', 'Scheduler').then($scheduler => {
        expectFollows($basic, $advanced);
        expectFollows($advanced, $scheduler);
      });
    });
  });
};

const expectDefaultTiming = () => {
  getField('Interval (seconds)').should('have.value', '900');
  getField('Minimum duration (seconds)').should('have.value', '60');
  getField('Maximum duration (seconds)').should('have.value', '180');
  getField('Flags at once (per interval)').should('have.value', '1');
};

const expectOfferedFlags = () => {
  getToggleAll('cartFailure').should('be.visible');
  getVariantCheckboxes('cartFailure').should($boxes => {
    expect(Cypress._.map($boxes, box => (box as HTMLInputElement).value)).to.deep.eq(CART_FAILURE_VARIANTS);
  });
  getVariantCheckboxes('adFailure').should('have.length', 1).and('have.value', 'on');
  getVariantCheckboxes('emitRawPii').should('not.exist');
  ['aiSlowResponse', 'aiRunawayAgent', 'productCatalogLockContention', 'adFailure'].forEach(flagName => {
    getVariantCheckboxes(flagName).should('have.length.greaterThan', 0);
  });
};

const expectValidationErrors = () => {
  setField('Interval (seconds)', '900');
  setField('Minimum duration (seconds)', '60');
  setField('Maximum duration (seconds)', '1000');
  clickButton('Start');
  expectError('Maximum duration must fit within the interval');
  expectStatus('Scheduler stopped');

  setField('Maximum duration (seconds)', '30');
  clickButton('Start');
  expectError('Maximum duration must be greater than or equal to the minimum duration');

  setField('Maximum duration (seconds)', '180');
  clickButton('None');
  getVariantCheckboxes('adFailure').should('not.be.checked');
  clickButton('Start');
  expectError('Select at least one flag variant to schedule');
  expectStatus('Scheduler stopped');
};

const expectPresets = () => {
  PRESETS.forEach(preset => cy.contains('button', preset).should('be.visible'));
  clickButton('Presentation (60s / 10-20s)');
  getField('Interval (seconds)').should('have.value', '60');
  getField('Minimum duration (seconds)').should('have.value', '10');
  getField('Maximum duration (seconds)').should('have.value', '20');
};

const startPresentationWithAdFailure = () => {
  clickButton('Presentation (60s / 10-20s)');
  getField('Interval (seconds)').should('have.value', '60');
  clickButton('None');
  getVariantCheckboxes('adFailure').should('not.be.checked');
  getVariantCheckboxes('adFailure').check();
  setField('Seed (optional, for reproducible patterns)', '42');
  clickButton('Start');
  expectStatus('Scheduler running');
};

const startPresentationWithAdAndCartFailure = (seed: string, flagsAtOnce: string) => {
  clickButton('Presentation (60s / 10-20s)');
  getField('Interval (seconds)').should('have.value', '60');
  clickButton('None');
  getVariantCheckboxes('adFailure').should('not.be.checked');
  getVariantCheckboxes('adFailure').check();
  getVariantCheckboxes('cartFailure').check();
  getVariantCheckboxes('cartFailure').should('be.checked');
  setField('Flags at once (per interval)', flagsAtOnce);
  if (seed) {
    setField('Seed (optional, for reproducible patterns)', seed);
  } else {
    getField('Seed (optional, for reproducible patterns)').clear();
  }
  clickButton('Start');
  expectStatus('Scheduler running');
};

const SCHEDULED_FLAGS = ['adFailure', 'cartFailure'];

const getActivated = (flags: Record<string, IFlag>, resting: Record<string, string>) =>
  SCHEDULED_FLAGS.filter(flagName => flags[flagName].defaultVariant !== resting[flagName]).map(flagName => ({
    flag: flagName,
    variant: flags[flagName].defaultVariant,
  }));

const waitForActivations = (resting: Record<string, string>, count: number) =>
  waitUntil(
    () => readFlags(),
    ({ flags }) => getActivated(flags, resting).length >= count,
    `${count} of ${SCHEDULED_FLAGS.join(', ')} to be active at once`,
    70000
  ).then(({ flags }) => getActivated(flags, resting));

const stopScheduler = (resting: Record<string, string>) => {
  cy.contains('button', 'Stop').click();
  expectStatus('Scheduler stopped');
  SCHEDULED_FLAGS.forEach(flagName => waitForDefaultVariant(flagName, resting[flagName], 5000));
};

const waitForAdFailure = (variant: string, timeoutMs: number) => waitForDefaultVariant('adFailure', variant, timeoutMs);

const restoreDefaultConfig = () => {
  visitScheduler();
  clickButton('Frequent (15m / 1-3m)');
  getField('Interval (seconds)').should('have.value', '900');
  setField('Flags at once (per interval)', '1');
  getField('Seed (optional, for reproducible patterns)').clear();
  clickButton('All');
  getVariantCheckboxes('adFailure').should('be.checked');
  clickButton('Start');
  expectStatus('Scheduler running');
  cy.contains('button', 'Stop').click();
  expectStatus('Scheduler stopped');
};

const stopSchedulerIfRunning = () => {
  cy.request(SCHEDULER_PATH).then(({ body }) => {
    if ((body as string).includes('Scheduler running')) {
      visitScheduler();
      cy.contains('button', 'Stop').click();
      expectStatus('Scheduler stopped');
    }
  });
};

describe('Flag scheduler', () => {
  const resting: Record<string, string> = {};

  const restoreScheduledFlags = () =>
    SCHEDULED_FLAGS.forEach(flagName => {
      setFlag(flagName, resting[flagName]);
      waitForDefaultVariant(flagName, resting[flagName], 30000);
    });

  before(() => {
    readFlags().then(({ flags }) => {
      SCHEDULED_FLAGS.forEach(flagName => {
        resting[flagName] = flags[flagName].defaultVariant;
      });
    });
  });

  afterEach(() => {
    stopSchedulerIfRunning();
    restoreScheduledFlags();
  });

  after(() => {
    restoreDefaultConfig();
    restoreScheduledFlags();
  });

  it('shows the default timing before the scheduler has run', () => {
    visitScheduler();
    expectDefaultTiming();
  });

  it('adds a Scheduler tab next to Basic and Advanced', () => {
    ['/feature/', '/feature/advanced', SCHEDULER_PATH].forEach(path => {
      cy.visit(path);
      expectNavigation();
    });
  });

  it('serves the scheduler page stopped by default', () => {
    cy.request(SCHEDULER_PATH).its('status').should('eq', 200);
    visitScheduler();
    expectStopped();
  });

  it('offers schedulable flags with their variants', () => {
    visitScheduler();
    expectOfferedFlags();
  });

  it('rejects unusable timings and an empty selection', () => {
    visitScheduler();
    expectValidationErrors();
  });

  it('fills the timing from a preset', () => {
    visitScheduler();
    expectPresets();
  });

  it('rejects zero interval, duration and concurrency', () => {
    visitScheduler();

    setField('Interval (seconds)', '0');
    submitBypassingBrowserValidation();
    expectError('Interval must be at least 1 second');

    setField('Interval (seconds)', '900');
    setField('Minimum duration (seconds)', '0');
    submitBypassingBrowserValidation();
    expectError('Minimum duration must be at least 1 second');

    setField('Minimum duration (seconds)', '60');
    setField('Flags at once (per interval)', '0');
    submitBypassingBrowserValidation();
    expectError('At least one flag has to be activated per interval');
    expectStatus('Scheduler stopped');
  });

  it('run the flag scheduler with the Presentation preset and stop it', () => {
    cy.log('step 1: the Scheduler tab is on every flagd-ui page');
    ['/feature/advanced', SCHEDULER_PATH, '/feature/'].forEach(path => {
      cy.visit(path);
      expectNavigation();
    });

    cy.log('step 2: open the scheduler from the dashboard');
    cy.contains('a', 'Basic').should('be.visible');
    cy.contains('a', 'Scheduler').click();
    cy.location('pathname').should('eq', SCHEDULER_PATH);
    cy.request(SCHEDULER_PATH).its('status').should('eq', 200);

    cy.log('step 3: the scheduler is stopped with the default timing');
    waitForLiveView();
    expectStopped();
    expectDefaultTiming();

    cy.log('step 4: the schedulable flags are offered');
    expectOfferedFlags();

    cy.log('step 5: unusable timings and an empty selection are rejected');
    expectValidationErrors();

    cy.log('step 6: the presets fill the timing');
    expectPresets();

    cy.log('step 7: start the Presentation preset with only adFailure and seed 42');
    startPresentationWithAdFailure();
    cy.contains('Active').should('be.visible');
    cy.contains('dt', 'Interval').next('dd').invoke('text').should('match', COUNTER);
    cy.contains('dt', 'Seed').next('dd').should('have.text', '42');
    cy.contains('dt', 'Currently active (').should('contain', 'of 1)');
    cy.contains('button', 'Restart').should('be.visible');
    cy.contains('button', 'Stop').should('be.visible');
    cy.get('#flash-info').should('contain', 'Scheduler started');
    cy.request(SCHEDULER_PATH).its('body').should('contain', 'Scheduler running');

    cy.log('step 8: adFailure is activated within the interval');
    waitForAdFailure('on', 60000);
    waitUntil(
      () => resolveBoolean('adFailure'),
      body => body.value === true,
      'flagd to resolve adFailure to true',
      15000
    );

    cy.log('step 9: stop the scheduler and see adFailure reverted');
    cy.contains('button', 'Stop').click();
    waitForAdFailure('off', 3000);
    cy.get('#flash-info').should('contain', 'Scheduler stopped');
    expectStatus('Scheduler stopped');
  });

  it('reverts an activation after its duration and records it', () => {
    visitScheduler();
    startPresentationWithAdFailure();
    waitForAdFailure('on', 60000);
    waitForAdFailure('off', 25000);
    cy.contains('Recent activations').should('be.visible');
    cy.contains('li', AD_FAILURE_ACTIVATION).should('be.visible');
    cy.contains('button', 'Stop').click();
    expectStatus('Scheduler stopped');
  });

  it('activates the same flag and variant first for the same seed', () => {
    visitScheduler();
    startPresentationWithAdAndCartFailure('42', '1');
    waitForActivations(resting, 1).then(([firstRun]) => {
      stopScheduler(resting);

      startPresentationWithAdAndCartFailure('42', '1');
      waitForActivations(resting, 1).then(([secondRun]) => {
        expect(secondRun).to.deep.eq(firstRun);
      });
      stopScheduler(resting);
    });
  });

  it('activates two distinct flags in one interval at concurrency 2', () => {
    visitScheduler();
    startPresentationWithAdAndCartFailure('', '2');
    waitForActivations(resting, 2).then(activated => {
      expect(activated.map(({ flag }) => flag)).to.have.members(SCHEDULED_FLAGS);
    });
    stopScheduler(resting);
  });
});

export {};
