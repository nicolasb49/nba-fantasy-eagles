import unittest

import numpy as np
import pandas as pd

from forecast.__main__ import profile, score, volatility_interval_radii


class ForecastTests(unittest.TestCase):
    def test_scoring_and_dnp(self):
        rows = pd.DataFrame({"pts":[12,None], "turnovers":[2,None], "dnp":[0,1]})
        rules = {"scoringType":"H2H_POINTS","scoringItems":[{"statId":0,"points":1},{"statId":11,"points":-2}]}
        self.assertEqual(list(score(rows,rules)), [8,0])

    def test_cutoff_and_outlier(self):
        rows = pd.DataFrame({"day":range(16),"fp":[5]*14+[50,999],"minutes":20,
                             "fga":8,"fta":2,"pts":12,"ast":2,"turnovers":1,"starter":1,"dnp":0})
        features = profile(rows,np.arange(16),15)
        self.assertEqual(features,profile(rows.iloc[:-1],np.arange(15),15))
        self.assertEqual(features["trend"],"unconfirmed rise")
        rows.loc[10:14,["minutes","fga","fp"]] = [30,12,16]
        self.assertEqual(profile(rows,np.arange(16),15)["trend"],"supported rise")

    def test_missed_opportunity(self):
        rows = pd.DataFrame({"day":[0,2],"fp":12,"minutes":20,"fga":8,"fta":2,"pts":12,
                             "ast":2,"turnovers":1,"starter":0,"dnp":0})
        self.assertEqual(profile(rows,np.arange(3),3)["recent"],8)

    def test_profile_detects_role_and_production_changes_from_prior_games(self):
        rows = pd.DataFrame({
            "day": range(15),
            "fp": [10] * 10 + [20] * 5,
            "minutes": [20] * 10 + [30] * 5,
            "fga": [8] * 10 + [14] * 5,
            "fta": [2] * 15, "pts": [10] * 10 + [20] * 5,
            "ast": [2] * 15, "turnovers": [1] * 15,
            "starter": [0] * 10 + [1] * 5, "dnp": [0] * 15,
        })
        features = profile(rows, np.arange(15), 15)
        self.assertEqual(features["role_shift"], "role increase")
        self.assertEqual(features["production_shift"], "production increase")
        self.assertGreater(features["volatility15"], 0)
        self.assertGreater(features["ewm5_fp"], features["long"])

        rows.loc[10:, ["fp", "minutes", "fga", "pts"]] = [0, 10, 2, 0]
        features = profile(rows, np.arange(15), 15)
        self.assertEqual(features["role_shift"], "role decrease")
        self.assertEqual(features["production_shift"], "production decrease")

    def test_volatility_intervals_calibrate_by_group_and_fall_back_when_sparse(self):
        volatility = np.arange(1, 10)
        errors = np.arange(1, 10)
        intervals = volatility_interval_radii(
            volatility, errors, [1, 5, 9], min_group=3)
        self.assertEqual(intervals["calibration_group_sizes"],
                         {"low": 3, "mid": 3, "high": 3})
        self.assertEqual(list(intervals["forecast_groups"]), ["low", "mid", "high"])
        self.assertEqual(list(intervals["forecast_radii"]), [3, 6, 9])

        sparse = volatility_interval_radii(
            volatility, errors, [1, 5, 9], min_group=4)
        self.assertEqual(list(sparse["forecast_radii"]), [9, 9, 9])
