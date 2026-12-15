import { reviews, topics, products, DEMO_NOW } from '../mocks/data.ts';
import { filterReviews } from '../domain/analytics.ts';
import type { Filters, Review } from '../domain/types.ts';

// Used by the demo analytics screens.
export interface ReviewRepository {
  list(filters: Filters): Review[];
}

export const mockReviewRepository: ReviewRepository = {
  list: filters => filterReviews(reviews, filters, DEMO_NOW),
};

export const mockCatalog = { topics, products };
