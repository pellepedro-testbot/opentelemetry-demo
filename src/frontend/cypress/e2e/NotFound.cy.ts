// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { getElementByField } from '../../utils/Cypress';
import { CypressFields } from '../../utils/enums/CypressFields';

const MISSING_PATH = '/this-page-does-not-exist';
// <title> element (with any attributes Next.js adds) whose text is exactly the not found page title
const NOT_FOUND_TITLE = /<title[^>]*>Otel Demo - Page Not Found<\/title>/;

describe('Not Found Page', () => {
  it('land on a missing page and go back home', () => {
    cy.log('step 1: request the missing page');
    cy.request({ url: MISSING_PATH, failOnStatusCode: false }).then(({ status, body }) => {
      expect(status).to.eq(404);
      expect(body).to.match(NOT_FOUND_TITLE);
      expect(body).to.include('404');
      expect(body).to.include('This page could not be found.');
    });

    cy.log('step 2: visit the missing page');
    cy.visit(MISSING_PATH, { failOnStatusCode: false });
    cy.title().should('eq', 'Otel Demo - Page Not Found');
    cy.contains('404').should('be.visible');
    cy.contains('This page could not be found.').should('be.visible');

    cy.log('step 3: the homepage link points to /');
    cy.contains('a', 'Go to homepage').should('have.attr', 'href', '/');

    cy.log('step 4: follow the homepage link');
    cy.contains('a', 'Go to homepage').click();
    cy.location('pathname').should('eq', '/');
    getElementByField(CypressFields.ProductCard, getElementByField(CypressFields.ProductList)).should(
      'have.length.greaterThan',
      0
    );
  });

  it('serves a 404 status with the not found page', () => {
    cy.request({ url: MISSING_PATH, failOnStatusCode: false }).then(({ status, body }) => {
      expect(status).to.eq(404);
      expect(body).to.match(NOT_FOUND_TITLE);
      expect(body).to.include('404');
      expect(body).to.include('This page could not be found.');
    });
  });

  it('links back to the homepage', () => {
    cy.visit(MISSING_PATH, { failOnStatusCode: false });
    cy.contains('a', 'Go to homepage').should('have.attr', 'href', '/');
  });
});

export {};
