export const MOCK_USER_ID = 952190739;

export const MOCK_VOCAB = [
  { id: 1, word: '안녕하세요', translation: 'здравствуйте', interval: 1,
    next_review: new Date().toISOString(), topic: null, level: 1, fav: false,
    mistakes: 0, ef: 2.5, reps: 0, synonyms: [], antonyms: [], senses: [] },
  { id: 2, word: '감사합니다', translation: 'спасибо', interval: 2,
    next_review: new Date(Date.now() - 86400000).toISOString(), topic: null, level: 1,
    fav: true, mistakes: 1, ef: 2.3, reps: 3, synonyms: [], antonyms: [], senses: [] },
  { id: 3, word: '사랑해', translation: 'люблю', interval: 4,
    next_review: new Date(Date.now() + 86400000).toISOString(), topic: null, level: 2,
    fav: false, mistakes: 0, ef: 2.5, reps: 0, synonyms: [], antonyms: [], senses: [] },
];

export const MOCK_CONFIG = {
  error_reporting: false, release: 'e2e', environment: 'test',
  client_sample_rate: 0, sentry_status: 'disabled', sentry_backend: 'none',
  sentry_quota_left: 0,
};
