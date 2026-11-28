// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { getElementByField } from '../../utils/Cypress';
import { CypressFields } from '../../utils/enums/CypressFields';

export interface ICartItem {
  productId: string;
  quantity: number;
}

export const DEFAULT_PRODUCT_ID = 'LS4PSXUNUM';

export const getSessionUserId = () =>
  cy.window().then(win => {
    const session = JSON.parse(win.localStorage.getItem('session') || '{}');
    expect(session.userId, 'session userId in localStorage').to.be.a('string').and.have.length.greaterThan(0);
    return session.userId as string;
  });

export const getCartItems = (sessionId: string) =>
  cy
    .request<{ items: ICartItem[] }>(`/api/cart?sessionId=${sessionId}`)
    .its('body.items') as unknown as Cypress.Chainable<ICartItem[]>;

export const getCartLine = (productId: string) => cy.get(`:has(> a[href="/product/${productId}"]):has(select)`);

export const openProduct = (productId = DEFAULT_PRODUCT_ID) => {
  cy.visit('/');
  getElementByField(CypressFields.ProductList)
    .find(`a[href="/product/${productId}"]`)
    .within(() => getElementByField(CypressFields.ProductCard).click());
  cy.location('pathname').should('eq', `/product/${productId}`);
  return getElementByField(CypressFields.ProductName)
    .should('be.visible')
    .invoke('text')
    .then(name => {
      expect(name.trim(), 'product name').to.have.length.greaterThan(0);
      return name.trim();
    });
};

export const addOpenProductToCart = (productId: string) => {
  cy.intercept('POST', '/api/cart*').as('addToCart');
  getElementByField(CypressFields.ProductAddToCart).click();
  cy.wait('@addToCart').its('response.statusCode').should('eq', 200);
  cy.location('pathname').should('eq', '/cart');
  getCartLine(productId).should('have.length', 1).and('be.visible');
};

export const addProductToCart = (productId = DEFAULT_PRODUCT_ID) =>
  openProduct(productId).then(name => {
    addOpenProductToCart(productId);
    return cy.wrap({ productId, name });
  });
