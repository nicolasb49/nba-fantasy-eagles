import unittest

import numpy as np
import pandas as pd

from forecast.__main__ import profile, score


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
