// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

import { waitUntil } from './polling';

const FLAGD_READ_URL = '/feature/api/read';
const FLAGD_WRITE_URL = '/feature/api/write';
const RESOLVE_BOOLEAN_URL = '/flagservice/flagd.evaluation.v1.Service/ResolveBoolean';

export interface IFlag {
  defaultVariant: string;
  description?: string;
  state?: string;
  targeting?: { if: unknown[] };
  variants: Record<string, unknown>;
}

export interface IFlagConfig {
  flags: Record<string, IFlag>;
}

export interface IResolveBooleanResponse {
  value: boolean;
  variant: string;
  reason: string;
}

export const readFlags = () => cy.request<IFlagConfig>('GET', FLAGD_READ_URL).its('body');

export const updateFlags = (update: (config: IFlagConfig) => void) =>
  readFlags().then(config => {
    update(config);
    cy.request('POST', FLAGD_WRITE_URL, { data: config });
  });

export const setFlag = (flagName: string, defaultVariant: string) =>
  updateFlags(config => {
    config.flags[flagName].defaultVariant = defaultVariant;
  });

export const resolveBoolean = (flagKey: string, context: Record<string, string> = {}) =>
  cy
    .request<IResolveBooleanResponse>({
      method: 'POST',
      url: RESOLVE_BOOLEAN_URL,
      body: { flagKey, context },
    })
    .its('body');

export const waitForResolvedVariant = (flagKey: string, variant: string, context: Record<string, string> = {}) =>
  waitUntil(
    () => resolveBoolean(flagKey, context),
    body => body.variant === variant,
    `flagd to resolve ${flagKey} to variant ${variant}`
  );

export const waitForDefaultVariant = (flagName: string, defaultVariant: string, timeoutMs = 30000) =>
  waitUntil(
    () => readFlags(),
    config => config.flags[flagName].defaultVariant === defaultVariant,
    `${flagName} defaultVariant to be ${defaultVariant}`,
    timeoutMs
  );
