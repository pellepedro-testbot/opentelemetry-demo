// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import {
  IFlag,
  readFlags,
  resolveBoolean,
  setFlag,
  updateFlags,
  waitForDefaultVariant,
  waitForResolvedVariant,
} from '../support/flags';
import { waitUntil } from '../support/polling';

const TARGETING_NOTICE = 'This flag has targeting rules.';
const TARGETED_PRODUCT = 'OLJCESPC7Z';
const UNTARGETED_PRODUCT = '66VCHSJNUP';

const visitDashboard = () => {
  cy.visit('/feature/');
  cy.get('[data-phx-main].phx-connected').should('exist');
};

const getFlagSelect = (flagName: string) => cy.get(`select[name="${flagName}"]`);

const getFlagCard = (flagName: string) => getFlagSelect(flagName).closest('.shadow-md');

const restoreFlag = (flagName: string, original: IFlag) =>
  updateFlags(config => {
    config.flags[flagName] = original;
  });

const expectOnlyProductCatalogFailureHasTargeting = () => {
  getFlagCard('productCatalogFailure').should('contain', TARGETING_NOTICE);
  cy.get('select[phx-change="flag_changed"]').each($select => {
    const flagName = $select.attr('name');
    if (flagName !== 'productCatalogFailure') {
      cy.wrap($select).closest('.shadow-md').should('not.contain', TARGETING_NOTICE);
    }
  });
};

const expectFlagCardsExist = () => {
  ['aiRunawayAgent', 'emitRawPii', 'aiSlowResponse', 'productCatalogLockContention'].forEach(flagName => {
    getFlagCard(flagName).should('contain', flagName);
  });
};

const expectDescriptionsInParagraphs = () =>
  readFlags().then(({ flags }) => {
    Object.entries(flags).forEach(([flagName, { description }]) => {
      getFlagCard(flagName).find('p.mb-4.text-sm').should('have.text', description);
    });
  });

const waitForTargetedVariant = (variant: string) =>
  waitUntil(
    () => readFlags(),
    ({ flags }) => (flags.productCatalogFailure.targeting?.if[1] as string) === variant,
    `productCatalogFailure targeting to resolve matches to ${variant}`
  );

describe('Flag dashboard', () => {
  describe('targeted flag', () => {
    let originalProductCatalogFailure: IFlag;

    before(() => {
      readFlags().then(({ flags }) => {
        originalProductCatalogFailure = flags.productCatalogFailure;
      });
    });

    after(() => {
      restoreFlag('productCatalogFailure', originalProductCatalogFailure);
      waitForTargetedVariant(originalProductCatalogFailure.targeting?.if[1] as string);
      waitForResolvedVariant('productCatalogFailure', 'off', { product_id: TARGETED_PRODUCT });
    });

    it('switch a targeted flag on in the flag dashboard', () => {
      cy.log('step 1: open the dashboard');
      visitDashboard();

      cy.log('step 2: only productCatalogFailure shows the targeting notice');
      expectOnlyProductCatalogFailureHasTargeting();

      cy.log('step 3: the AI, PII and lock contention flags have cards');
      expectFlagCardsExist();

      cy.log('step 4: every description is a small paragraph');
      expectDescriptionsInParagraphs();

      cy.log('step 5: switch productCatalogFailure on');
      getFlagSelect('productCatalogFailure').select('on');
      waitForTargetedVariant('on').then(({ flags }) => {
        expect(flags.productCatalogFailure.defaultVariant).to.eq('off');
      });
      getFlagSelect('productCatalogFailure').should('have.value', 'on');

      cy.log('step 6: flagd fails only the targeted product');
      waitForResolvedVariant('productCatalogFailure', 'on', { product_id: TARGETED_PRODUCT })
        .its('value')
        .should('eq', true);
      resolveBoolean('productCatalogFailure', { product_id: UNTARGETED_PRODUCT }).its('value').should('eq', false);

      cy.log('step 7: the dashboard still reads on after a reload');
      visitDashboard();
      getFlagSelect('productCatalogFailure').should('have.value', 'on');

      cy.log('step 8: switch productCatalogFailure back off');
      getFlagSelect('productCatalogFailure').select('off');
      waitForTargetedVariant('off');
    });

    it('shows the targeting notice only on productCatalogFailure', () => {
      visitDashboard();
      expectOnlyProductCatalogFailureHasTargeting();
    });

    it('lists the AI, PII and lock contention flags', () => {
      visitDashboard();
      expectFlagCardsExist();
    });

    it('shows every description in a small paragraph', () => {
      visitDashboard();
      expectDescriptionsInParagraphs();
    });
  });

  describe('flag changed elsewhere', () => {
    let originalAdFailure: IFlag;

    before(() => {
      readFlags().then(({ flags }) => {
        originalAdFailure = flags.adFailure;
      });
    });

    after(() => {
      restoreFlag('adFailure', originalAdFailure);
      waitForDefaultVariant('adFailure', originalAdFailure.defaultVariant);
    });

    it('see a flag change made elsewhere appear on the open dashboard', () => {
      cy.log('step 1: open the dashboard with adFailure off');
      visitDashboard();
      getFlagSelect('adFailure').should('have.value', 'off');

      cy.log('step 2: switch adFailure on through the API');
      setFlag('adFailure', 'on');

      cy.log('step 3: the open dashboard shows on without a reload');
      getFlagSelect('adFailure').should('have.value', 'on');

      cy.log('step 4: switch adFailure back off on the page');
      getFlagSelect('adFailure').select('off');
      waitForDefaultVariant('adFailure', 'off');

      cy.log('step 5: the dashboard reads off after a reload');
      visitDashboard();
      getFlagSelect('adFailure').should('have.value', 'off');
      readFlags().its('flags.adFailure.defaultVariant').should('eq', 'off');
    });
  });
});

export {};
