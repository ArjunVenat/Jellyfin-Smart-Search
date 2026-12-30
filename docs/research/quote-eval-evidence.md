# Is the quote search eval sound?

Checked 2026-12-30, before the locked test ran. Status: **current**. The rules that came out of this are in [ADR-004](../arch/ADR-004-evaluation-plan.md), "What v1 uses".

**Question.** If quote search passes its locked test, does that show it works?

**Answer.** Not as the suite was written. Its structure was sound: marks fixed in advance, a locked set, a rival method, code as the judge. But some test queries
were faulty, some behaviour had no mark, the samples were small enough to pass by luck, and nothing used words typed by a real person or checked the video itself.

## 1. What we measured

Practice titles only, on a copy of the whole-library index. The locked titles were not searched.

| Check | Queries | Right in the top 3 |
|---|---|---|
| One missing word, all | 400 | 96.5% |
| ... the shortened quote is still said word for word somewhere | 106 | 87.7% (80-93) |
| ... the quote is really damaged | 294 | 99.7% (98-100) |
| Expanded contraction ("do not" for "don't"), all | 400 | 88.2% (85-91) |
| ... really damaged, 4-6 typed words | 47 | 61.7% (47-74) |
| ... really damaged, 7 or more | 345 | 93.9% (91-96) |

Brackets are 95% ranges (Wilson [1]), in percent. They treat queries as independent, so they are somewhat too narrow.

- **Faulty queries.** Dropping a word can leave a shorter quote that is said exactly in another title. Search returns that perfect match and is marked wrong.
- **A real weakness without a mark.** Expanded contractions are an ordinary way to type a line, and they fail often when the quote is short.
- **The 10-second landing rule is not hiding bad results.** Allowing only 3 s before to 1 s after the start of the line changed the top 3 by at most half a point for
  the types with a mark (200 queries a type).

**Found by reading the code:** quotes nobody says were drawn from practice titles even in the locked run; ranges treated episodes of one series as unrelated; the committed
hash covered the queries but not the judge, the search or the index.

## 2. How often luck decides

Chance of scoring at least 95%, computed from the binomial distribution:

| True success rate | 250 queries | 1,000 queries |
|---|---|---|
| 94% (should fail) | 26% | 10% |
| 96% (should pass) | 80% | 95% |

The same reasoning sets the other sample sizes:

- **Misquotes:** a score of 80% has a 95% range of 63-91% with 30 quotes and 73-86% with 150.
- **Listening check:** 95% of 200 has a range of 91-97%.
- **Library access:** no leak in 8 tries still allows a true leak rate of 31%. No leak in 1,000 allows 0.3%.

## 3. Real misremembered quotes

Nobody is available to type quotes from memory, and lines an AI misremembers on purpose are guesses at what people do. People do type half-remembered lines when they ask
others to name a film or show. TOMT-KIS [2] holds 1.28 million such questions from Reddit, 47% with an identified answer.

- **Yield:** in the first 8% of the posts, about 50 quotes come from titles in the test index and look like a reworded real line (60% or more of the words shared, by plain
  overlap, not by our search). About half are from TV. All posts together might give about 600 before review; that scales up one early slice.
- **The named answer can be wrong.** The dataset's authors measured 92% precision for their answer extraction [2]. So a named title is a lead, not a label: the line must be found in that title's subtitles.
- **Memory errors are normal in such posts.** An earlier study cited in [3] found false memories in 240 of 2,755 questions.
- **Bias:** these people could not name the title, so their lines may be more obscure than what a library's owner types. Reading the subtitles to find the real line also favours lines
  that stayed close to it, so dropped quotes are counted and reported.
- Microsoft's smaller film set [3] had quotes too, but none from a title in the index.

## 4. What published work supports

| Choice in the plan | Support | How far it goes |
|---|---|---|
| Use real queries beside generated ones | In TREC's 2025 track, system scores on generated and on real film questions agreed fairly well (Kendall's tau 0.847), but less with questions elicited from assessors (0.737 and 0.703) [4]. On another collection, real queries were shorter than generated ones [5] | About ranking systems on long questions and passages, not quote search. [5] has 82 queries |
| Report each kind of error by itself | CheckList: one held-out score often overestimates a model, so test specific behaviours [6] | Language models, not search. Abstract read |
| Right or wrong, no grades | Clearer and more consistent labels than 1-5 scales [7] | Practitioners' advice |
| Run the locked test once, limit retries | Reusing a holdout adaptively "can easily lead to overfitting to the holdout set itself" [8] | We use the warning, not the paper's algorithm. Abstract read |
| Wilson ranges | Recommended for small samples; the textbook range is unreliable [1] | Abstract read |
| Resample whole series and films | The cluster bootstrap gives consistent estimates in the models studied [9] | The authors call the theory mixed. Abstract read |

## 5. What rests on our own judgement

No source sets these numbers: the pass marks, "half the words" for a misquote, 5 seconds in the listening check, two retries, and the sample sizes (chosen from the arithmetic in
section 2). No published set of misremembered film and TV lines was found in a short search.

## References

Checked 2026-12-30. For 1, 6, 8 and 9 only the abstract was read; for the others, the passages cited, not the whole text.

1. L. D. Brown, T. T. Cai, A. DasGupta. Interval Estimation for a Binomial Proportion. *Statistical Science* 16, 101-133, 2001. [doi:10.1214/ss/1009213286](https://doi.org/10.1214/ss/1009213286)
2. M. Fröbe, E. O. Schmidt, M. Hagen. A Large-Scale Dataset for Known-Item Question Performance Prediction. QPP++ 2023, CEUR-WS vol. 3366. [Paper](https://ceur-ws.org/Vol-3366/paper-03.pdf), [dataset](https://huggingface.co/datasets/webis/tip-of-my-tongue-known-item-search) (Apache 2.0)
3. J. Arguello, A. Ferguson, E. Fine, B. Mitra, H. Zamani, F. Diaz. Tip of the Tongue Known-Item Retrieval: A Case Study in Movie Identification. CHIIR 2021, 5-14. [doi:10.1145/3406522.3446021](https://doi.org/10.1145/3406522.3446021), [text](https://arxiv.org/abs/2101.07124), [dataset](https://github.com/microsoft/Tip-of-the-Tongue-Known-Item-Retrieval-Dataset-for-Movie-Identification) (CC BY-SA 4.0)
4. J. Arguello, F. Diaz, M. Fröbe, T. E. Kim, B. Mitra. Overview of the TREC 2025 Tip-of-the-Tongue Track. 2026. [arXiv:2601.20671](https://arxiv.org/abs/2601.20671)
5. H. A. Rahmani, V. Ramineni, E. Yilmaz, N. Craswell, B. Mitra. Towards Understanding Bias in Synthetic Data for Evaluation. 2025. [arXiv:2506.10301](https://arxiv.org/abs/2506.10301)
6. M. T. Ribeiro, T. Wu, C. Guestrin, S. Singh. Beyond Accuracy: Behavioral Testing of NLP Models with CheckList. ACL 2020. [2020.acl-main.442](https://aclanthology.org/2020.acl-main.442/)
7. H. Husain, S. Shankar. AI Evals: Everything You Need to Know. 2026. [hamel.dev](https://hamel.dev/blog/posts/evals-faq/)
8. C. Dwork, V. Feldman, M. Hardt, T. Pitassi, O. Reingold, A. Roth. Generalization in Adaptive Data Analysis and Holdout Reuse. 2015. [arXiv:1506.02629](https://arxiv.org/abs/1506.02629)
9. C. A. Field, A. H. Welsh. Bootstrapping Clustered Data. *Journal of the Royal Statistical Society B* 69, 369-390, 2007. [doi:10.1111/j.1467-9868.2007.00593.x](https://doi.org/10.1111/j.1467-9868.2007.00593.x)
