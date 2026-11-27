000100*****************************************************************
000200* CUSTMAST  -  CUSTOMER MASTER FILE           RECFM=FB           
000300* OWNER: RETAIL BANKING SYSTEMS (RBS)      LAST CHANGE: 2014-06-30
000400* NOTE : ADDRESS LAYOUT DEPENDS ON CUST-ADDR-TYPE (D/F)          
000500*****************************************************************
000600 01  CUSTOMER-RECORD.                                            
000700     05  CUST-ID                 PIC 9(8).                       
000800     05  CUST-TYPE               PIC X.                          
000900         88  CUST-PERSONAL       VALUE 'P'.                      
001000         88  CUST-BUSINESS       VALUE 'B'.                      
001100     05  CUST-NAME               PIC X(30).                      
001200     05  CUST-ADDR-TYPE          PIC X.                          
001300         88  ADDR-DOMESTIC       VALUE 'D'.                      
001400         88  ADDR-FOREIGN        VALUE 'F'.                      
001500     05  CUST-ADDRESS.                                           
001600         10  ADDR-LINE-1         PIC X(30).                      
001700         10  ADDR-CITY           PIC X(20).                      
001800         10  ADDR-STATE          PIC X(2).                       
001900         10  ADDR-ZIP            PIC 9(5).                       
002000     05  CUST-ADDRESS-FOREIGN REDEFINES CUST-ADDRESS.            
002100         10  FADDR-LINE-1        PIC X(30).                      
002200         10  FADDR-COUNTRY       PIC X(20).                      
002300         10  FADDR-POSTCODE      PIC X(7).                       
002400     05  OPEN-DATE               PIC 9(8).                       
002500     05  BALANCE                 PIC S9(9)V99 COMP-3.            
002600     05  CREDIT-LIMIT            PIC S9(7)V99 COMP-3.            
002700     05  RISK-SCORE              PIC S9(4)   COMP.               
002800     05  LAST-TXN-AMT            PIC S9(5)V99.                   
002900     05  PHONE-COUNT             PIC 9.                          
003000     05  PHONE-NUMBERS OCCURS 3 TIMES.                           
003100         10  PHONE-NUMBER        PIC X(12).                      
003200     05  STATUS-CODE             PIC X.                          
003300         88  STATUS-ACTIVE       VALUE 'A'.                      
003400         88  STATUS-CLOSED       VALUE 'C'.                      
003500         88  STATUS-DELINQUENT   VALUE 'D'.                      
003600     05  FILLER                  PIC X(10).                      
