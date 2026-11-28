// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { getElementByField } from '../../utils/Cypress';
import { CypressFields } from '../../utils/enums/CypressFields';
import {
  addOpenProductToCart,
  addProductToCart,
  DEFAULT_PRODUCT_ID,
  getCartItems,
  getCartLine,
  getSessionUserId,
  openProduct,
} from '../support/cart';

const DECLINED_CARD = '1234-5678-9012-3456';
const VALID_CARD = '4432-8015-6152-0454';

const placeOrderWithCard = (cardNumber: string) => {
  cy.get('input[name="creditCardNumber"]').clear().type(cardNumber);
  cy.get('input[name="creditCardNumber"]').should('have.value', cardNumber);
  getElementByField(CypressFields.CheckoutPlaceOrder).click();
};

const placeDeclinedOrder = (productId: string) => {
  cy.once('uncaught:exception', () => false);
  placeOrderWithCard(DECLINED_CARD);
  cy.wait('@placeOrder').then(({ response }) => {
    expect(response?.statusCode, 'checkout status').to.eq(422);
  });
  cy.location('pathname').should('eq', '/cart').and('not.contain', '/cart/checkout/');
  getCartLine(productId).should('have.length', 1).and('be.visible');
};

const placeValidOrder = () => {
  placeOrderWithCard(VALID_CARD);
  cy.wait('@placeOrder').then(({ response }) => {
    expect(response?.statusCode, 'checkout status').to.eq(200);
    const { orderId } = response?.body as { orderId: string };
    expect(orderId, 'orderId').to.be.a('string').and.have.length.greaterThan(0);
    cy.location('pathname').should('eq', `/cart/checkout/${orderId}`);
  });
};

const expectOrderConfirmation = (productName: string) => {
  cy.contains('h4', 'Order Items').should('be.visible');
  cy.contains('h5', productName).should('be.visible');
  cy.contains('Quantity: 1').should('be.visible');
};

describe('Checkout with a declined card', () => {
  beforeEach(() => {
    cy.intercept('POST', '/api/checkout*').as('placeOrder');
  });

  it('buy a product, have the card declined, fix the card and place the order', () => {
    const productId = DEFAULT_PRODUCT_ID;

    cy.log('step 1: open the product page');
    openProduct(productId).then(productName => {
      cy.location('pathname').should('eq', `/product/${productId}`);
      getElementByField(CypressFields.ProductName).should('have.text', productName);

      cy.log('step 2: add the product to the cart');
      addOpenProductToCart(productId);
      cy.location('pathname').should('eq', '/cart');
      getCartLine(productId).should('contain', productName);

      cy.log('step 3: place the order with a declined card');
      placeDeclinedOrder(productId);
      cy.location('pathname').should('eq', '/cart');
      getCartLine(productId).should('contain', productName);

      cy.log('step 4: fix the card and place the order again');
      placeValidOrder();
      cy.location('pathname').should('contain', '/cart/checkout/');

      cy.log('step 5: the confirmation shows the product and the cart is empty');
      expectOrderConfirmation(productName);
      getSessionUserId().then(userId => {
        getCartItems(userId).should('have.length', 0);
      });
    });
  });

  it('keeps the product in the cart after a decline', () => {
    addProductToCart().then(({ productId, name }) => {
      placeDeclinedOrder(productId);
      getCartLine(productId).should('contain', name);
    });
  });

  it('stays on the cart page after a decline', () => {
    addProductToCart().then(({ productId }) => {
      placeDeclinedOrder(productId);
      cy.location('pathname').should('not.contain', '/cart/checkout/');
    });
  });

  it('places the order when retried with a valid card', () => {
    addProductToCart().then(({ productId, name }) => {
      placeDeclinedOrder(productId);
      placeValidOrder();
      expectOrderConfirmation(name);
    });
  });
});

export {};
