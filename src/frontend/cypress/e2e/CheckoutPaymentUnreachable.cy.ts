// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { getElementByField } from '../../utils/Cypress';
import { CypressFields } from '../../utils/enums/CypressFields';
import { addProductToCart, getCartLine } from '../support/cart';
import { setFlag, waitForResolvedVariant } from '../support/flags';

describe('Checkout while payment is unreachable', () => {
  after(() => {
    setFlag('paymentUnreachable', 'off');
    waitForResolvedVariant('paymentUnreachable', 'off');
  });

  it('place an order while payment is unreachable', () => {
    cy.log('step 1: add the first product to the cart');
    addProductToCart().then(({ productId }) => {
      cy.log('step 2: make the payment service unreachable');
      setFlag('paymentUnreachable', 'on');
      waitForResolvedVariant('paymentUnreachable', 'on');

      cy.log('step 3: place the order with a valid card');
      cy.intercept('POST', '/api/checkout*').as('placeOrder');
      cy.once('uncaught:exception', () => false);
      getElementByField(CypressFields.CheckoutPlaceOrder).click();
      cy.wait('@placeOrder').its('response.statusCode').should('eq', 500);

      cy.log('step 4: stay on the cart with the product still listed');
      cy.location('pathname').should('eq', '/cart');
      getCartLine(productId).should('be.visible');
    });
  });
});

export {};
