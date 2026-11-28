// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { addProductToCart, getCartItems, getCartLine, getSessionUserId } from '../support/cart';

const CART_HEADINGS = ['Product', 'Quantity', 'Price', 'Total'];

// label whose whole text is "Product", the first heading of the cart table
const getHeadingLabels = () =>
  cy
    .contains('label', /^Product$/)
    .parent()
    .children('label');

// drops the currency symbol and thousands separators, keeping digits and the decimal point
const parseAmount = (text: string) => Number(text.replace(/[^0-9.]/g, ''));

const getQuantitySelect = (productId: string) => getCartLine(productId).find('select');

const expectTotalIsQuantityTimesPrice = (productId: string, quantity: number) =>
  getHeadingLabels().then($labels => {
    const labels = Cypress._.map($labels, label => label.textContent);
    const priceColumn = labels.indexOf('Price');
    const totalColumn = labels.indexOf('Total');
    expect(priceColumn, 'Price column').to.be.greaterThan(-1);
    expect(totalColumn, 'Total column').to.be.greaterThan(-1);
    getCartLine(productId).should($line => {
      const $cells = $line.children();
      const price = parseAmount($cells.eq(priceColumn).text());
      const total = parseAmount($cells.eq(totalColumn).text());
      expect(price, 'price').to.be.greaterThan(0);
      expect(total, `total of ${quantity} x ${price}`).to.be.closeTo(price * quantity, 0.005);
    });
  });

const selectQuantity = (productId: string, from: number, to: number) => {
  cy.intercept('POST', '/api/cart*').as('updateCart');
  getQuantitySelect(productId).select(String(to));
  cy.wait('@updateCart')
    .its('request.body.item')
    .should('deep.include', { productId, quantity: to - from });
  getQuantitySelect(productId).should('have.value', String(to));
};

const expectStoredQuantity = (productId: string, quantity: number) =>
  getSessionUserId().then(userId => {
    getCartItems(userId).then(items => {
      const lines = items.filter(item => item.productId === productId);
      expect(lines, `cart lines for ${productId}`).to.have.length(1);
      expect(lines[0].quantity).to.eq(quantity);
    });
  });

const reloadCart = (productId: string) => {
  cy.reload();
  getCartLine(productId).should('be.visible');
};

describe('Cart quantity', () => {
  it('change the quantity of a cart line', () => {
    cy.log('step 1: add a product with quantity 1');
    addProductToCart().then(({ productId }) => {
      cy.log('step 2: the cart table has Product, Quantity, Price and Total headings');
      getHeadingLabels().should($labels => {
        expect(Cypress._.map($labels, label => label.textContent)).to.deep.eq(CART_HEADINGS);
      });

      cy.log('step 3: the line quantity is a dropdown from 1 to 10 with 1 selected');
      getQuantitySelect(productId)
        .find('option')
        .should($options => {
          expect(Cypress._.map($options, option => (option as HTMLOptionElement).value)).to.deep.eq(
            Cypress._.range(1, 11).map(String)
          );
        });
      getQuantitySelect(productId).should('have.value', '1');

      cy.log('step 4: select 3 and see the total update');
      selectQuantity(productId, 1, 3);
      expectTotalIsQuantityTimesPrice(productId, 3);

      cy.log('step 5: reload and see quantity 3 kept');
      reloadCart(productId);
      getQuantitySelect(productId).should('have.value', '3');
      expectStoredQuantity(productId, 3);

      cy.log('step 6: select 2, reload and see quantity 2 kept');
      selectQuantity(productId, 3, 2);
      reloadCart(productId);
      getQuantitySelect(productId).should('have.value', '2');
      expectStoredQuantity(productId, 2);
      expectTotalIsQuantityTimesPrice(productId, 2);
    });
  });

  it('has Product, Quantity, Price and Total headings', () => {
    addProductToCart();
    getHeadingLabels().should($labels => {
      expect(Cypress._.map($labels, label => label.textContent)).to.deep.eq(CART_HEADINGS);
    });
  });

  it('offers quantities 1 to 10 with the added quantity selected', () => {
    addProductToCart().then(({ productId }) => {
      getQuantitySelect(productId)
        .should('not.have.attr', 'data-cy', 'currency-switcher')
        .find('option')
        .should($options => {
          expect(Cypress._.map($options, option => (option as HTMLOptionElement).value)).to.deep.eq(
            Cypress._.range(1, 11).map(String)
          );
        });
      getQuantitySelect(productId).should('have.value', '1');
    });
  });

  it('shows a line total of quantity times price', () => {
    addProductToCart().then(({ productId }) => {
      selectQuantity(productId, 1, 3);
      expectTotalIsQuantityTimesPrice(productId, 3);
    });
  });

  it('sends the quantity difference and keeps it after reload', () => {
    addProductToCart().then(({ productId }) => {
      selectQuantity(productId, 1, 3);
      reloadCart(productId);
      getQuantitySelect(productId).should('have.value', '3');
      expectStoredQuantity(productId, 3);
    });
  });

  it('lowers the quantity to the selected value without duplicating the line', () => {
    addProductToCart().then(({ productId }) => {
      selectQuantity(productId, 1, 5);
      selectQuantity(productId, 5, 2);
      reloadCart(productId);
      getQuantitySelect(productId).should('have.value', '2');
      expectStoredQuantity(productId, 2);
    });
  });
});

export {};
