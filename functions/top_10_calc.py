"""Functions for calculating video rankings based on number of votes."""

from datetime import datetime
from classes.typing import ArchiveRecord
from functions.general import sample_item_without_replacement
from functions.messages import err
from data.globals import local_top_10_archive_csv_path
import pandas as pd


def process_shifted_voting_data(df: pd.DataFrame):
    """Given a set of data obtained from a "shifted" CSV (ie. a votes CSV with
    annotation columns inserted after every original column), return a view of
    rows containing just the data fields, with the "shifted" cells removed."""
    # Ignore the first column and odd-indexed columns
    return df.iloc[:, 2::2]


def get_titles_to_urls_mapping(
    titles_df: pd.DataFrame, urls_df: pd.DataFrame
) -> dict[str, str]:
    """Given an (unshifted) titles df and a matching one of URLs,
    return a dictionary that maps each title to its corresponding URL.

    If the same title maps to multiple URLs, the last-encountered title-to-URL
    mapping will be used."""
    titles_to_urls = {}

    # Using numpy indexing to flatten since pandas would just return
    # a dataframe with NA cells where the condition was False
    nonempty = titles_df.notna().to_numpy()
    titles = titles_df.to_numpy()[nonempty]
    urls = urls_df.to_numpy()[nonempty]

    for title, url in zip(titles, urls, strict=True):
        titles_to_urls[title] = url

    return titles_to_urls


def get_titles_to_uploaders(
    titles_to_urls: dict[str, str], videos_data: dict[str, dict]
) -> dict[str, str]:
    """Given a dictionary mapping titles to urls, look up the
    return a dictionary that maps each title to its corresponding URL."""

    titles_to_uploaders = {}

    for title, url in titles_to_urls.items():
        video_data = videos_data[url]
        titles_to_uploaders[title] = (
            video_data["uploader"] if video_data is not None else None
        )

    return titles_to_uploaders


def create_top10_csv_data(
    title_rows: pd.DataFrame,
    titles_to_urls: dict[str, str],
    titles_to_uploaders: dict[str, str],
    scoring_func,
    upload_date: datetime,
    anniversaries: list[int],
    archive_records: list[ArchiveRecord]
) -> list[dict]:
    """Given a list of title rows, use a scoring function to calculate
    rankings for all titles, and generate the CSV data for a Top 10 CSV file.
    The resulting file includes the top 10 videos from those provided, an
    Honorable Mentions list containing all videos that didn't make the top 10,
    and a History section which sources old videos published on anniversaries of
    the current showcase month.

    Mappings for URLs and uploaders must be supplied to populate the URL and
    Uploader columns.

    For the History section, the upload date, desired year-anniversaries, and a
    list of master archive records must also be supplied."""

    # Calculate a ranked list of videos, highest ranked first, with tie-breaks
    # resolved automatically by random choice.
    ranked_records = calc_ranked_records(
        title_rows, titles_to_urls, titles_to_uploaders, scoring_func
    )

    if len(ranked_records) < 10:
        raise Exception(
            f"Cannot create data for calculated Top 10 spreadsheet; there are only {len(ranked_records)} entries"
        )

    # Separate the top 10 videos from the rest.
    top_10_records = ranked_records[:10]
    non_top_10_records = ranked_records[10:]

    # For the non-top 10 videos, we don't care about tie breaks, so remove the
    # Notes for those entries.
    for record in non_top_10_records:
        if record["Notes"] == 'Tie broken randomly by computer':
            record['Notes'] = ''

    # If any of the non-top 10 videos would have made it into the top 10 but
    # were excluded due to a tie break, add a special note for them.
    tenth_place_record = top_10_records[9]
    for record in non_top_10_records:
        if record["Votes"] == tenth_place_record["Votes"]:
            record["Notes"] = "Missed out on top 10 due to tie break"
        else:
            break

    # Create some heading rows and blank rows.
    honorable_mentions_heading = {"Title": "HONORABLE MENTIONS"}
    history_heading = {"Title": "HISTORY"}
    blank_row = {"Title": ""}

    # Read the Top 10 Pony Videos master archive and extract records for the 1
    # year, 5 year, and 10 year anniversaries of the upload date.
    history = get_history(archive_records, upload_date, anniversaries)

    # Create history records for each of the anniversaries.
    s = lambda n: "" if n == 1 else "s"
    anni_headings = {y: {"Title": f"{y} year{s(y)} ago"} for y in anniversaries}
    anni_records = {}
    for years_ago in anniversaries:
        records = history.get(years_ago, [])

        # Sort the archive records by rank, so that they match the ordering in
        # the calculated top 10 spreadsheet.
        records = sorted(records, key=lambda r: r["rank"])
        anni_records[years_ago] = []
        for record in records:
            link = record["link"]
            alt_link = record["alternate_link"]
            anni_record = {
                "Title": record["title"],
                "Uploader": record["channel"],
                "URL": link,
            }

            if alt_link != link:
                anni_record["Notes"] = f'Alt link: {record["alternate_link"]}'

            anni_records[years_ago].append(anni_record)

    # Assemble all the rows together.
    output_records = []
    output_records += top_10_records
    output_records.append(blank_row)
    output_records.append(honorable_mentions_heading)
    output_records.append(blank_row)
    output_records += non_top_10_records
    output_records.append(blank_row)
    output_records.append(history_heading)
    output_records.append(blank_row)
    for years_ago in anniversaries:
        output_records.append(anni_headings[years_ago])
        output_records.append(blank_row)
        for anni_record in anni_records[years_ago]:
            output_records.append(anni_record)
        output_records.append(blank_row)

    return output_records


def calc_ranked_records(
    titles_df: pd.DataFrame,
    titles_to_urls: dict[str, str],
    titles_to_uploaders: dict[str, str],
    scoring_func,
    min_votes = 1
) -> list[dict]:
    """Given a dataframe of title rows, where each row represents the titles voted on
    in one ballot, calculate the frequency of occurrence of each title and
    generate a set of data records for the top 10 spreadsheet.

    A scoring function must be supplied which accepts the title rows as input,
    and returns a score for each title, plus the total possible score. These
    scores are used to determine the ranking of each record."""

    # Ensure each (non-blank) title row has at least the minimum allowed number of titles.
    vote_counts = titles_df.apply(lambda row: row.notna().sum(), axis=1)
    sub_min_idx = vote_counts.index[(vote_counts < min_votes) & (vote_counts != 0)].tolist()

    if len(sub_min_idx):
        idx = sub_min_idx[0]
        # The ballot line is reported as 2 indices after the row index, since
        # most editors start row indices at 1, and there's a header row that
        # needs to be skipped.
        raise ValueError(
            f"Error when calculating rankings; at least {min_votes} votes are "
            f"required in each ballot, but ballot line {idx + 2} has only {vote_counts[idx]}"
        )

    total_voters = (vote_counts > 0).sum()
    scores, total_score = scoring_func(titles_df)

    scores_df = pd.DataFrame(scores.items(), columns=['Title', 'Votes'])
    scores_df['Percentage'] = (scores_df['Votes'] * 100 / total_score).map(lambda p: f'{p:.4f}%')
    scores_df['Uploader'] = scores_df['Title'].map(titles_to_uploaders)
    scores_df['URL'] = scores_df['Title'].map(titles_to_urls)
    scores_df['Notes'] = ''

    # If any row has the same score, then they are tied, and we need to break
    # such ties in order to produce a ranked top 10. To do this we group each row
    # by its score, then build a ranked top 10 by randomly shuffling within each group.
    scores_df = scores_df.groupby('Votes').apply(lambda tied: tied.sample(frac=1)).reset_index('Votes')
    # Groupby sorts in ascending order so it needs to be reversed
    scores_df = scores_df.iloc[::-1].reset_index(drop=True)
    scores_df.loc[scores_df['Votes'].duplicated(keep=False), 'Notes'] = 'Tie broken randomly by computer'

    # Temporarily set uploaders to the url so that they are not treated as the same
    scores_df.loc[scores_df['Uploader'].isna(), 'Uploader'] = scores_df['URL']

    # If the same creator places multiple times, allow only their highest
    # placing video in the top 10, and put the rest in honorable mentions
    duplicated_creators = scores_df['Uploader'].duplicated()
    scores_df.loc[duplicated_creators, 'Notes'] = 'Duplicate Creator'
    duplicates = scores_df[duplicated_creators]
    non_duplicate = scores_df[~duplicated_creators]

    top_10 = non_duplicate.iloc[:10]
    # Reshuffle remainder ties since duplicates are added into that group
    remainder = pd.concat([duplicates, non_duplicate.iloc[10:]]).groupby('Votes').apply(lambda tied: tied.sample(frac=1)).reset_index('Votes')
    remainder = remainder.iloc[::-1]

    final: pd.DataFrame = pd.concat([top_10, remainder])
    final.loc[final['Uploader'] == final['URL'], 'Uploader'] = ''
    final['Max Votes'] = total_score
    final['Total Voters'] = total_voters

    return final[['Title', 'Uploader', 'Percentage', 'Votes', 'Max Votes', 'Total Voters', 'URL', 'Notes']].to_dict('records')


def score_by_total_votes(title_rows: pd.DataFrame):
    """Given a list of title rows, return a dictionary mapping each title to the
    number of times it occurs in all rows. Blank titles are ignored.

    For example, if the title "Example" appears in 6 of the given rows, then
    "Example" will receive a score of 6.

    The total number of eligible ballots (ie. non-blank ballots) is also
    returned, which allows scores to be expressed as a percentage of the total
    number of ballots."""
    title_rows = title_rows.copy()
    # Instead of having 10 columns of titles, melt into a dataframe with a single column
    # for all titles, and a new column that indicates which ballot the title came from
    title_rows['ballot id'] = title_rows.index
    ballot_votes_long = title_rows.melt(id_vars='ballot id', value_name='title', ignore_index=False).dropna()

    individual_scores = ballot_votes_long.groupby('title').size()
    total_ballots = ballot_votes_long.groupby('ballot id').ngroups

    return individual_scores, total_ballots


def score_weight_by_ballot_size(title_rows: pd.DataFrame):
    """Given a list of title rows, return a dictionary mapping each title to a
    score. The score is calculated as follows:

    * The ballot with the most votes (usually 10) is defined to be a "full"
      ballot.
    * Each ballot is given a weighting between 0 and 1, which is calculated as:

          number of votes / full ballot size

      For example, if the full ballot size is 10, a ballot with 6 votes has a
      weighting of 6 / 10 = 0.6.
    * The votes for each title are counted up, but each vote is weighted
      according to the ballot's weighting.

    Blank titles are ignored.

    The theoretical maximum score is also returned, to allow scores to be
    expressed as a percentage."""
    title_rows = title_rows.copy()
    title_rows['ballot id'] = title_rows.index

    ballot_votes_long = title_rows.melt(id_vars='ballot id', value_name='title', ignore_index=False).dropna()

    # Treat the largest ballot count as the full ballot size, then give each
    # title a weight based on how many votes its ballot has
    full_ballot_size = ballot_votes_long.groupby('ballot id')['title'].count().max()
    ballot_votes_long['weight'] = ballot_votes_long.groupby('ballot id')['title'].transform('count') / full_ballot_size

    # Max total score a title can get is the sum of each ballot's weight
    individual_scores = ballot_votes_long.groupby('title')['weight'].sum()
    max_total_score = ballot_votes_long.groupby('ballot id')['weight'].first().sum()

    return individual_scores, max_total_score


def score_half_weight_by_ballot_size(
    title_rows: pd.DataFrame,
) -> tuple[dict[str, int], float]:
    """Given a list of title rows, return a dictionary mapping each title to a
    score. The score is calculated as follows:

    * Each ballot is given a weighting between 0 and 1. If the ballot contains
      5 or more titles, the weighting is 1. Otherwise, it is n/5, where n is
      the number of titles in the ballot.

      For example, if the ballot contains 7 titles, it has a weighting of 1.
      If the ballot contains 3 titles, it has a weighting of 3 / 5 = 0.6.
    * The votes for each title are counted up, and each vote is weighted
      according to the ballot's weighting.

    The theoretical maximum score is also returned, to allow scores to be
    expressed as a percentage."""
    title_rows = title_rows.copy()
    title_rows['ballot id'] = title_rows.index
    ballot_votes_long = title_rows.melt(id_vars='ballot id', value_name='title', ignore_index=False).dropna()

    ballot_votes_long['weight'] = (ballot_votes_long.groupby('ballot id')['title'].transform('count') / 5).clip(upper=1)

    individual_scores = ballot_votes_long.groupby('title')['weight'].sum()
    max_total_score = ballot_votes_long.groupby('ballot id')['weight'].first().sum()

    return individual_scores, max_total_score


def get_history(
    archive_records: list[ArchiveRecord],
    from_date: datetime,
    anniversaries: list[int]
) -> dict[int, dict]:
    """Given a set of archive records (in the format specified by the header of
    the Top 10 Pony Videos master archive), return all records which occurred on
    a given anniversary from the given date. For example, if the from date is
    April 2024 and the anniversaries are 1, 5, and 10 years, the selected
    records should be from April 2023, April 2019, and April 2013."""

    month, year = from_date.month, from_date.year

    # Index the archive records by month-year.
    month_year_records = {}
    for archive_record in archive_records:
        month_year = (int(archive_record["month"]), int(archive_record["year"]))
        if month_year not in month_year_records:
            month_year_records[month_year] = []
        month_year_records[month_year].append(archive_record)

    history_records = {}
    for num_years in anniversaries:
        anni_year = year - num_years
        try:
            # For each anniversary, get the entries for the archive for that
            # month and year.
            history_records[num_years] = month_year_records[(month, anni_year)]
        except KeyError:
            anni_date = datetime(anni_year, month, 1)
            anni_month_year_str = anni_date.strftime("%B %Y")
            err(
                f"Warning: No historical entries found for {anni_month_year_str}. Your local copy of the Top 10 Pony Videos master archive ({local_top_10_archive_csv_path}) may be out of date, or you may be running a calculation on old voting data."
            )

    return history_records
