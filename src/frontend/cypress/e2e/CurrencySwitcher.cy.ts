// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { getElementByField } from '../../utils/Cypress';
import { CypressFields } from '../../utils/enums/CypressFields';

// path of a single product page, e.g. /product/OLJCESPC7Z
const PRODUCT_PATH = /^\/product\/[^/]+$/;

const getCurrencyOptions = () =>
  getElementByField(CypressFields.CurrencySwitcher)
    .find('option')
    .then($options => Cypress._.map($options, option => (option as HTMLOptionElement).value));

const visitHomeWithFreshSession = () => {
  cy.clearLocalStorage();
  cy.visit('/');
  getElementByField(CypressFields.ProductCard, getElementByField(CypressFields.ProductList)).should(
    'have.length.greaterThan',
    0
  );
  getElementByField(CypressFields.CurrencySwitcher).find('option').should('have.length.greaterThan', 1);
};

const expectAlphabeticalOptions = () =>
  getCurrencyOptions().then(options => {
    expect(options).to.deep.eq([...options].sort());
  });

const expectOptionsMatchSupportedCurrencies = () =>
  cy.request<string[]>('/api/currency').then(({ body: supported }) => {
    getCurrencyOptions().then(options => {
      expect(options).to.have.length(new Set(options).size);
      expect([...options].sort()).to.deep.eq([...supported].sort());
    });
  });

const expectUsdSelectedButNotFirst = () => {
  getElementByField(CypressFields.CurrencySwitcher).should('have.value', 'USD');
  getCurrencyOptions().then(options => {
    expect(options).to.include('USD');
    expect(options[0]).to.not.eq('USD');
  });
};

const switchToEurAndOpenProduct = () => {
  getElementByField(CypressFields.CurrencySwitcher).select('EUR');
  getElementByField(CypressFields.CurrencySwitcher).should('have.value', 'EUR');
  getElementByField(CypressFields.ProductCard).each($card => {
    cy.wrap($card).should('contain', '€');
  });

  getElementByField(CypressFields.ProductCard).first().click();
  cy.location('pathname').should('match', PRODUCT_PATH);
  getElementByField(CypressFields.CurrencySwitcher).should('have.value', 'EUR');
  getElementByField(CypressFields.ProductPrice, getElementByField(CypressFields.ProductDetail)).should('contain', '€');
};

describe('Currency Switcher', () => {
  it('switch the shop currency to EUR', () => {
    cy.log('step 1: open the shop with a fresh session');
    visitHomeWithFreshSession();

    cy.log('step 2: currencies are listed alphabetically');
    expectAlphabeticalOptions();

    cy.log('step 3: currencies match the supported currency list, each once');
    expectOptionsMatchSupportedCurrencies();

    cy.log('step 4: USD is selected and is not the first option');
    expectUsdSelectedButNotFirst();

    cy.log('step 5: switch to EUR and open a product');
    switchToEurAndOpenProduct();
  });

  it('lists currencies alphabetically', () => {
    visitHomeWithFreshSession();
    expectAlphabeticalOptions();
  });

  it('keeps USD selected by default even though it is not the first option', () => {
    visitHomeWithFreshSession();
    expectUsdSelectedButNotFirst();
  });

  it('offers every supported currency exactly once', () => {
    visitHomeWithFreshSession();
    expectOptionsMatchSupportedCurrencies();
  });

  it('keeps EUR selected on the product page', () => {
    visitHomeWithFreshSession();
    switchToEurAndOpenProduct();
  });
});

export {};
